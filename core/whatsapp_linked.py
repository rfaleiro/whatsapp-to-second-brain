from __future__ import annotations

import io
import json
import mimetypes
import queue
import sys
import threading
import time
import types
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import settings
from core.filter import ExtractedNote
from core.reminders import dispatch_google_reminder, extract_reminder_command, parse_reminder_text
from core.storage import append_to_markdown, save_media_file
from core.summarizer import summarize_audio_note, summarize_image_note, summarize_note

LOG_FILE = Path("./logs/webhook_events.jsonl")
MAX_BACKFILL_PAGES = 12
BOT_REPLY_PREFIX = "🧠 *Second Brain"


def is_bot_reply_text(text: str) -> bool:
    """Return True if a message was sent by this bot (prevents infinite self-chat loops)."""
    stripped = (text or "").lstrip()
    return stripped.startswith((BOT_REPLY_PREFIX, "🧠 Second Brain"))


def format_confirmation_reply(structured: dict) -> str:
    """Format a clean WhatsApp confirmation reply with destination and top 5 takeaways."""
    title = structured.get("title", "Note Saved")
    dest = structured.get("book_file") or structured.get("area_file", "Inbox.md")
    tags = " ".join(f"#{t.lstrip('#')}" for t in structured.get("tags", [])[:4])
    book = (structured.get("book") or "").strip()

    lines = [
        f"{BOT_REPLY_PREFIX} Logged*",
        f"📌 *{title}*",
        f"📁 `{dest}`" + (f"  |  🏷️ {tags}" if tags else ""),
    ]
    if book:
        lines.append(f"📚 Book: *{book}*")

    takeaways = [str(t).strip() for t in (structured.get("takeaways") or []) if str(t).strip()][:5]
    if takeaways:
        lines.append("")
        lines.append("*Top Takeaways:*")
        for idx, item in enumerate(takeaways, start=1):
            lines.append(f"{idx}. {item}")
    elif structured.get("summary"):
        lines.append("")
        lines.append(structured["summary"].strip()[:400])

    if structured.get("error"):
        lines.append("")
        lines.append("_(Saved as fallback — LLM temporarily unavailable)_")

    return "\n".join(lines)


def format_reminder_reply(reminder: dict, sync_result: dict) -> str:
    """Format a loop-safe WhatsApp confirmation reply for `!remind me`."""
    lines = [
        f"{BOT_REPLY_PREFIX} Reminder Set*",
        f"⏰ *{reminder['title']}*",
        f"📅 {reminder['due_date']} at {reminder['due_time']} ({reminder['timezone']})",
    ]
    if reminder.get("alert_minutes_before", 0) > 0:
        lines.append(f"🔔 Alert: {reminder['alert_minutes_before']} min before")

    if sync_result.get("calendar_created"):
        lines.append("✅ Google Calendar alarm set")
    elif sync_result.get("configured"):
        err = sync_result.get("calendar_error") or sync_result.get("error") or "failed"
        lines.append(f"⚠️ Google Calendar: {err[:120]}")

    if sync_result.get("task_created"):
        lines.append("✅ Google Task added")
    elif sync_result.get("configured") and sync_result.get("task_error"):
        lines.append(f"⚠️ Google Task: {sync_result['task_error'][:120]}")

    if not sync_result.get("configured"):
        lines.append("ℹ️ Add `GOOGLE_REMINDER_WEBHOOK_URL` in `.env` to also sync Calendar alarm & Google Tasks")

    lines.append("📁 `Areas/Tasks.md`")
    return "\n".join(lines)


def _ensure_magic_fallback() -> None:
    """Allow importing neonize on systems without native libmagic installed."""
    if "magic" in sys.modules:
        return
    try:
        import magic  # noqa: F401
    except ImportError:
        stub = types.ModuleType("magic")
        stub.from_buffer = lambda buf, mime=True: "application/octet-stream"  # type: ignore[attr-defined]
        stub.from_file = (  # type: ignore[attr-defined]
            lambda path, mime=True: mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        )
        sys.modules["magic"] = stub


def render_qr_png(qr_data: bytes | str) -> bytes:
    """Render a WhatsApp QR payload string/bytes as PNG image bytes."""
    import segno

    text = qr_data.decode("utf-8", errors="ignore") if isinstance(qr_data, bytes) else qr_data
    qr = segno.make_qr(text)
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=8, border=2)
    return buf.getvalue()


def extract_jid_user(jid_str: str) -> str:
    """Extract the bare user/phone/LID token from a string JID like '16505551234:12@s.whatsapp.net'."""
    if not jid_str:
        return ""
    user_part = jid_str.split("@", 1)[0]
    user_part = user_part.split(":", 1)[0]
    return user_part.strip()


def is_self_conversation(conv_jids: list[str], my_users: set[str]) -> bool:
    """Return True if any JID on a HistorySync Conversation belongs to the user's self-chat."""
    known_self = {u.strip() for u in my_users if u and u.strip()}
    if not known_self:
        return False
    for raw in conv_jids:
        if not raw or raw.endswith("@g.us") or raw.endswith("@broadcast") or raw.endswith("@newsletter"):
            continue
        if extract_jid_user(raw) in known_self:
            return True
    return False


def is_self_chat_message(
    *,
    is_from_me: bool,
    is_group: bool,
    chat_user: str,
    sender_user: str,
    my_users: set[str],
    recipient_alt_user: str = "",
) -> bool:
    """Return True only for messages sent by the user in their own 'Message Yourself' chat."""
    if is_group or not is_from_me:
        return False

    chat_clean = (chat_user or "").strip()
    sender_clean = (sender_user or "").strip()
    alt_clean = (recipient_alt_user or "").strip()

    if not chat_clean:
        return False

    known_self = {u.strip() for u in my_users if u and u.strip()}
    if known_self:
        if chat_clean in known_self:
            return True
        if alt_clean and alt_clean in known_self:
            return True

    # Fallback: in self-chat, Chat.User and Sender.User match when using the same addressing mode.
    return bool(sender_clean and chat_clean == sender_clean)


def normalize_timestamp_seconds(raw_ts: int | float | None) -> float:
    """Normalize Unix timestamp (seconds or milliseconds) into Unix seconds."""
    if not raw_ts:
        return time.time()
    ts = float(raw_ts)
    if ts > 1e11:
        ts /= 1000.0
    return ts


def load_seen_message_ids(log_file: Path = LOG_FILE) -> set[str]:
    """Load previously processed message IDs from the JSONL audit log."""
    seen: set[str] = set()
    if not log_file.exists():
        return seen
    try:
        for line in log_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            msg_id = record.get("message_id")
            if msg_id:
                seen.add(str(msg_id))
    except Exception:
        pass
    return seen


@dataclass
class LinkedWhatsAppState:
    status: str = "disconnected"  # disconnected | connecting | qr_ready | connected | logged_out | error
    qr_png: bytes | None = None
    qr_updated_at: float | None = None
    connected_user: str = ""
    last_error: str = ""
    captured_notes: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=50))
    activity_log: deque[str] = field(default_factory=lambda: deque(maxlen=150))
    # Backfill tracking
    backfill_status: str = "idle"  # idle | waiting_for_anchor | syncing | processing | done | error
    backfill_days: int = 30
    backfill_found: int = 0
    backfill_processed: int = 0
    backfill_skipped: int = 0
    backfill_message: str = ""


class LinkedWhatsAppManager:
    """Background WhatsApp Linked Device ('Message Yourself') listener powered by neonize."""

    def __init__(self, session_db: Path | None = None):
        self.session_db = Path(session_db or settings.whatsapp_session_db).expanduser()
        self.state_file = self.session_db.parent / "state.json"
        self.state = LinkedWhatsAppState()
        self._lock = threading.Lock()
        self._client: Any = None
        self._thread: threading.Thread | None = None
        self._started_at: float = 0.0
        self._min_live_ts: float = 0.0
        self._my_users: set[str] = set()
        self._seen_ids: set[str] = load_seen_message_ids()
        self._bot_sent_ids: set[str] = set()
        self._last_anchor: dict[str, Any] | None = None
        self._active_book: str = ""

        # Backfill state
        self._backfill_active: bool = False
        self._backfill_cutoff_ts: float = 0.0
        self._backfill_pages_requested: int = 0
        self._backfill_chat: tuple[str, str] | None = None
        self._backfill_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self._backfill_worker: threading.Thread | None = None

        self._load_persisted_state()

    def _load_persisted_state(self) -> None:
        if not self.state_file.exists():
            return
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            if isinstance(data.get("last_anchor"), dict):
                self._last_anchor = data["last_anchor"]
            if data.get("min_live_ts"):
                self._min_live_ts = float(data["min_live_ts"])
            if data.get("active_book"):
                self._active_book = str(data["active_book"])
        except Exception:
            pass

    def _save_persisted_state(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "last_anchor": self._last_anchor,
                "min_live_ts": self._min_live_ts,
                "active_book": self._active_book,
            }
            self.state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self.state.activity_log.appendleft(f"[{ts}] {msg}")

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "status": self.state.status,
                "qr_png": self.state.qr_png,
                "qr_updated_at": self.state.qr_updated_at,
                "connected_user": self.state.connected_user,
                "last_error": self.state.last_error,
                "captured_notes": list(self.state.captured_notes),
                "activity_log": list(self.state.activity_log),
                "session_exists": self.session_db.exists(),
                "session_db": str(self.session_db),
                "has_anchor": self._last_anchor is not None,
                "backfill_status": self.state.backfill_status,
                "backfill_days": self.state.backfill_days,
                "backfill_found": self.state.backfill_found,
                "backfill_processed": self.state.backfill_processed,
                "backfill_skipped": self.state.backfill_skipped,
                "backfill_message": self.state.backfill_message,
                "active_book": self._active_book,
            }

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.is_running():
            return

        self.session_db.parent.mkdir(parents=True, exist_ok=True)
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)

        with self._lock:
            self.state.status = "connecting"
            self.state.last_error = ""
            self.state.qr_png = None
        self._started_at = time.time()
        if not self._min_live_ts:
            self._min_live_ts = self._started_at - 90
            self._save_persisted_state()
        self._log("Starting WhatsApp Linked Device client...")

        self._thread = threading.Thread(target=self._run_loop, name="whatsapp-linked", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        client = self._client
        if client is not None:
            try:
                client.stop()
            except Exception:
                pass
        with self._lock:
            self.state.status = "disconnected"
            self.state.qr_png = None
        self._log("Disconnected WhatsApp Linked Device listener.")

    def logout_and_reset(self) -> None:
        """Log out from WhatsApp and delete the saved session DB so a new QR can be scanned."""
        client = self._client
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass
            try:
                client.stop()
            except Exception:
                pass

        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)

        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self.session_db}{suffix}")
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass
        if self.state_file.exists():
            try:
                self.state_file.unlink()
            except OSError:
                pass

        with self._lock:
            self.state.status = "disconnected"
            self.state.qr_png = None
            self.state.connected_user = ""
            self.state.last_error = ""
            self._my_users.clear()
            self._last_anchor = None
            self._min_live_ts = 0.0
            self._backfill_active = False
            self.state.backfill_status = "idle"
            self.state.backfill_message = ""
        self._log("Logged out and cleared saved WhatsApp session.")

    def start_backfill(self, days: int = 30) -> dict[str, Any]:
        """Request past 'Message Yourself' messages from the phone for the last `days` days."""
        days = max(1, min(int(days), 365))
        with self._lock:
            if self.state.status != "connected" or self._client is None:
                msg = "WhatsApp must be connected before running backfill."
                self.state.backfill_status = "error"
                self.state.backfill_message = msg
                return {"status": "error", "message": msg}

            self._backfill_active = True
            self._backfill_cutoff_ts = time.time() - (days * 86400)
            self._backfill_pages_requested = 0
            self.state.backfill_days = days
            self.state.backfill_found = 0
            self.state.backfill_processed = 0
            self.state.backfill_skipped = 0
            anchor = dict(self._last_anchor) if self._last_anchor else None

        self._ensure_backfill_worker()

        if not anchor:
            msg = (
                f"Ready to pull the last {days} days! Open WhatsApp → Message Yourself on your phone "
                "and send `!backfill` (it won't be saved as a note) to start the history sync."
            )
            with self._lock:
                self.state.backfill_status = "waiting_for_anchor"
                self.state.backfill_message = msg
            self._log(msg)
            return {"status": "waiting_for_anchor", "message": msg}

        return self._trigger_history_request(anchor)

    def _trigger_history_request(self, anchor: dict[str, Any]) -> dict[str, Any]:
        client = self._client
        if client is None:
            return {"status": "error", "message": "Client not connected"}

        try:
            from neonize.utils.jid import build_jid

            chat_user = anchor["chat_user"]
            chat_server = anchor.get("chat_server") or "s.whatsapp.net"

            # Build candidate chat JIDs: try Phone Number JID first (many iOS/Android
            # WhatsApp builds ignore ON_DEMAND history sync addressed to @lid), plus the
            # original chat JID if different.
            candidates: list[tuple[str, str]] = []
            try:
                me = client.get_me()
                if getattr(me, "JID", None) and me.JID.User:
                    candidates.append((me.JID.User, me.JID.Server or "s.whatsapp.net"))
            except Exception:
                pass
            if (chat_user, chat_server) not in candidates:
                candidates.append((chat_user, chat_server))

            with self._lock:
                self._backfill_chat = candidates[0]
                self._backfill_pages_requested += 1
                page_num = self._backfill_pages_requested
                self.state.backfill_status = "syncing"
                self.state.backfill_message = (
                    f"Requesting history page {page_num} from your phone (last {self.state.backfill_days} days)..."
                )

            for cand_user, cand_server in candidates:
                chat_jid = build_jid(cand_user, cand_server)
                self._log(
                    f"Requesting history sync page {page_num} from phone "
                    f"(chat={cand_user}@{cand_server}, anchor={anchor['message_id']})..."
                )
                client.request_history_sync(
                    chat=chat_jid,
                    message_id=anchor["message_id"],
                    from_me=True,
                    timestamp=int(anchor["timestamp"]),
                    count=50,
                )
            return {"status": "syncing", "message": self.state.backfill_message}
        except Exception as exc:
            msg = f"Failed to request history sync: {exc}"
            with self._lock:
                self._backfill_active = False
                self.state.backfill_status = "error"
                self.state.backfill_message = msg
            self._log(msg)
            return {"status": "error", "message": msg}

    def _ensure_backfill_worker(self) -> None:
        if self._backfill_worker is not None and self._backfill_worker.is_alive():
            return
        self._backfill_worker = threading.Thread(
            target=self._backfill_worker_loop, name="whatsapp-backfill-worker", daemon=True
        )
        self._backfill_worker.start()

    def _backfill_worker_loop(self) -> None:
        while True:
            item = self._backfill_queue.get()
            try:
                client = self._client
                if client is None:
                    continue
                self._process_captured_payload(
                    client=client,
                    msg=item["msg"],
                    msg_id=item["msg_id"],
                    sender_id=item["sender_id"],
                    ts_sec=item["ts_sec"],
                    msg_type_hint=item.get("msg_type", "text"),
                    text=item.get("text", ""),
                    is_backfill=True,
                )
                with self._lock:
                    self.state.backfill_processed += 1
                    if self._backfill_queue.empty() and not self._backfill_active:
                        self.state.backfill_status = "done"
                        self.state.backfill_message = (
                            f"Backfill complete: categorized {self.state.backfill_processed} notes "
                            f"(skipped {self.state.backfill_skipped} already-saved/empty)."
                        )
                # Gentle pacing between historical Gemini calls
                time.sleep(0.4)
            except Exception as exc:
                self._log(f"Backfill item error: {exc}")
            finally:
                self._backfill_queue.task_done()

    def _refresh_self_identity(self, client: Any) -> None:
        try:
            me = client.get_me()
            users: set[str] = set()
            if getattr(me, "JID", None) and me.JID.User:
                users.add(me.JID.User)
            if getattr(me, "LID", None) and me.LID.User:
                users.add(me.LID.User)
            if settings.allowed_sender_phone:
                digits = "".join(ch for ch in settings.allowed_sender_phone if ch.isdigit())
                if digits:
                    users.add(digits)
            display = getattr(me, "PushName", "") or (me.JID.User if getattr(me, "JID", None) else "")
            phone = me.JID.User if getattr(me, "JID", None) and me.JID.User else ""
            label = f"{display} (+{phone})" if display and phone else (f"+{phone}" if phone else display)
            with self._lock:
                self._my_users.update(users)
                if label:
                    self.state.connected_user = label
        except Exception as exc:
            self._log(f"Could not read account identity yet: {exc}")

    def _run_loop(self) -> None:
        try:
            _ensure_magic_fallback()
            from neonize.client import NewClient
            from neonize.events import (
                ConnectedEv,
                DisconnectedEv,
                HistorySyncEv,
                LoggedOutEv,
                MessageEv,
                PairStatusEv,
            )
            from neonize.utils.message import extract_text

            client = NewClient(str(self.session_db))
            self._client = client

            @client.event.qr
            def on_qr(_client: NewClient, qr_bytes: bytes) -> None:
                try:
                    png = render_qr_png(qr_bytes)
                    with self._lock:
                        self.state.qr_png = png
                        self.state.qr_updated_at = time.time()
                        self.state.status = "qr_ready"
                    self._log("QR code ready — scan it in WhatsApp > Linked Devices.")
                except Exception as exc:
                    with self._lock:
                        self.state.last_error = f"QR render error: {exc}"
                    self._log(f"QR render error: {exc}")

            @client.event(PairStatusEv)
            def on_pair(_client: NewClient, ev: PairStatusEv) -> None:
                user = ev.ID.User if getattr(ev, "ID", None) else ""
                with self._lock:
                    if user:
                        self._my_users.add(user)
                        self.state.connected_user = f"+{user}"
                    self.state.qr_png = None
                    self.state.status = "connected"
                self._log(f"Paired successfully with WhatsApp account +{user}!")

            @client.event(ConnectedEv)
            def on_connected(_client: NewClient, _ev: ConnectedEv) -> None:
                self._refresh_self_identity(_client)
                with self._lock:
                    self.state.status = "connected"
                    self.state.qr_png = None
                    self.state.last_error = ""
                    who = self.state.connected_user or "WhatsApp"
                self._log(f"Connected to {who}. Listening to 'Message Yourself' chat...")

            @client.event(DisconnectedEv)
            def on_disconnected(_client: NewClient, _ev: DisconnectedEv) -> None:
                with self._lock:
                    if self.state.status != "logged_out":
                        self.state.status = "connecting"
                self._log("Connection interrupted; waiting to reconnect...")

            @client.event(LoggedOutEv)
            def on_logged_out(_client: NewClient, _ev: LoggedOutEv) -> None:
                with self._lock:
                    self.state.status = "logged_out"
                    self.state.qr_png = None
                self._log("Session was logged out from your phone. Click 'Unlink & Reset Session' to pair again.")

            @client.event(HistorySyncEv)
            def on_history_sync(_client: NewClient, ev: HistorySyncEv) -> None:
                try:
                    self._handle_history_sync(_client, ev, extract_text)
                except Exception as exc:
                    self._log(f"Error handling history sync: {exc}")

            @client.event(MessageEv)
            def on_message(_client: NewClient, ev: MessageEv) -> None:
                try:
                    self._handle_message(_client, ev, extract_text)
                except Exception as exc:
                    self._log(f"Error processing message: {exc}")

            client.connect()
        except Exception as exc:
            with self._lock:
                self.state.status = "error"
                self.state.last_error = str(exc)
            self._log(f"Client error: {exc}")
        finally:
            self._client = None

    def _handle_history_sync(self, client: Any, ev: Any, extract_text: Any) -> None:
        data = ev.Data
        sync_type = getattr(data, "syncType", None)
        convs = list(getattr(data, "conversations", []))
        self._log(f"HistorySyncEv arrived (syncType={sync_type}, conversations={len(convs)}, active={self._backfill_active}).")

        if not self._backfill_active:
            return

        if not self._my_users:
            self._refresh_self_identity(client)

        # Enrich known self IDs from any phone<->LID mappings included in the sync chunk
        for mapping in getattr(data, "phoneNumberToLidMappings", []):
            pn = extract_jid_user(getattr(mapping, "pnJID", ""))
            lid = extract_jid_user(getattr(mapping, "lidJID", ""))
            if pn and lid and (pn in self._my_users or lid in self._my_users):
                self._my_users.add(pn)
                self._my_users.add(lid)

        matching_items: list[dict[str, Any]] = []
        oldest_in_batch: tuple[float, str, str, str] | None = None
        total_self_msgs_in_chunk = 0

        for conv in getattr(data, "conversations", []):
            conv_jids = [
                getattr(conv, "ID", ""),
                getattr(conv, "newJID", ""),
                getattr(conv, "oldJID", ""),
            ]
            if not is_self_conversation(conv_jids, self._my_users):
                continue

            conv_id = getattr(conv, "ID", "")
            conv_user = extract_jid_user(conv_id)
            conv_server = conv_id.split("@", 1)[1] if "@" in conv_id else "s.whatsapp.net"

            for hs_msg in getattr(conv, "messages", []):
                wmi = hs_msg.message
                key = wmi.key
                if not getattr(key, "fromMe", False):
                    continue

                msg_id = str(getattr(key, "ID", "") or "")
                ts_sec = normalize_timestamp_seconds(getattr(wmi, "messageTimestamp", 0))
                if not msg_id:
                    continue

                total_self_msgs_in_chunk += 1
                if oldest_in_batch is None or ts_sec < oldest_in_batch[0]:
                    oldest_in_batch = (ts_sec, msg_id, conv_user, conv_server)

                if ts_sec < self._backfill_cutoff_ts:
                    continue

                with self._lock:
                    if msg_id in self._seen_ids:
                        self.state.backfill_skipped += 1
                        continue

                msg = wmi.message
                has_image = bool(msg.imageMessage.ListFields())
                has_audio = bool(msg.audioMessage.ListFields())
                text = (extract_text(msg) or "").strip()

                if text.lower() in {"!backfill", "/backfill"} or is_bot_reply_text(text):
                    continue
                if not (text or has_image or has_audio):
                    with self._lock:
                        self.state.backfill_skipped += 1
                    continue

                matching_items.append(
                    {
                        "msg": msg,
                        "msg_id": msg_id,
                        "sender_id": conv_user,
                        "ts_sec": ts_sec,
                        "text": text,
                        "msg_type": "audio" if has_audio else ("image" if has_image else "text"),
                    }
                )

        # Process oldest -> newest so Inbox.md and Areas/*.md stay chronological
        matching_items.sort(key=lambda x: x["ts_sec"])
        for item in matching_items:
            with self._lock:
                self._seen_ids.add(item["msg_id"])
                self.state.backfill_found += 1
                self.state.backfill_status = "processing"
            self._backfill_queue.put(item)

        self._log(
            f"History sync chunk received: {total_self_msgs_in_chunk} self-chat messages inspected, "
            f"{len(matching_items)} queued for categorization."
        )

        # Decide whether to page further back toward cutoff_ts
        should_page = (
            oldest_in_batch is not None
            and total_self_msgs_in_chunk > 0
            and oldest_in_batch[0] > self._backfill_cutoff_ts
            and self._backfill_pages_requested < MAX_BACKFILL_PAGES
        )

        if should_page and oldest_in_batch is not None:
            next_anchor = {
                "timestamp": int(oldest_in_batch[0]),
                "message_id": oldest_in_batch[1],
                "chat_user": oldest_in_batch[2],
                "chat_server": oldest_in_batch[3],
            }
            self._trigger_history_request(next_anchor)
        else:
            with self._lock:
                self._backfill_active = False
                if self._backfill_queue.empty():
                    self.state.backfill_status = "done"
                    self.state.backfill_message = (
                        f"Backfill complete: categorized {self.state.backfill_processed} notes "
                        f"(skipped {self.state.backfill_skipped} already-saved/empty)."
                    )
                else:
                    self.state.backfill_status = "processing"
                    self.state.backfill_message = (
                        f"All history fetched ({self.state.backfill_found} notes found). "
                        "Categorizing with Gemini..."
                    )
            self._log("Finished fetching history pages from phone.")

    def _handle_message(self, client: Any, ev: Any, extract_text: Any) -> None:
        info = ev.Info
        source = info.MessageSource

        if not self._my_users:
            self._refresh_self_identity(client)

        chat_user = getattr(source.Chat, "User", "")
        chat_server = getattr(source.Chat, "Server", "") or "s.whatsapp.net"
        sender_user = getattr(source.Sender, "User", "")
        recipient_alt_user = getattr(source.RecipientAlt, "User", "") if hasattr(source, "RecipientAlt") else ""

        if not is_self_chat_message(
            is_from_me=bool(source.IsFromMe),
            is_group=bool(source.IsGroup),
            chat_user=chat_user,
            sender_user=sender_user,
            my_users=self._my_users,
            recipient_alt_user=recipient_alt_user,
        ):
            return

        msg_id = str(getattr(info, "ID", "") or f"wa.{int(time.time())}")
        ts_sec = normalize_timestamp_seconds(getattr(info, "Timestamp", 0))
        msg = ev.Message
        text = (extract_text(msg) or "").strip()

        # Triple-layer infinite-loop guard: never process our own confirmation replies
        with self._lock:
            if msg_id in self._bot_sent_ids:
                return
        if is_bot_reply_text(text):
            with self._lock:
                self._bot_sent_ids.add(msg_id)
                self._seen_ids.add(msg_id)
            return

        # Always record the latest self-chat anchor for on-demand history backfill
        anchor = {
            "chat_user": chat_user,
            "chat_server": chat_server,
            "message_id": msg_id,
            "timestamp": int(ts_sec),
        }
        self._last_anchor = anchor
        self._save_persisted_state()

        # Special reminder command: `!remind me tomorrow at 3pm call the dentist`
        reminder_body = extract_reminder_command(text)
        if reminder_body is not None:
            with self._lock:
                if msg_id in self._seen_ids:
                    return
                self._seen_ids.add(msg_id)
            if not reminder_body:
                self._send_safe_reply(
                    client,
                    ev,
                    f"{BOT_REPLY_PREFIX}* — Send e.g. `!remind me tomorrow at 3pm call the dentist`.",
                )
                return
            self._handle_reminder_command(
                client=client,
                ev=ev,
                raw_text=text,
                reminder_body=reminder_body,
                msg_id=msg_id,
                sender_id=sender_user or chat_user,
                ts_sec=ts_sec,
            )
            return

        # Special reading-session command: `!book Atomic Habits` or `!book clear`
        if text.lower().startswith("!book") or text.lower().startswith("/book"):
            book_arg = text[5:].strip()
            if not book_arg or book_arg.lower() in {"clear", "off", "none", "stop"}:
                self._active_book = ""
                self._save_persisted_state()
                self._log("Cleared active reading-session book.")
                self._send_safe_reply(client, ev, f"{BOT_REPLY_PREFIX}* — Cleared active reading-session book.")
            else:
                self._active_book = book_arg
                self._save_persisted_state()
                self._log(f"Active reading-session book set to: '{book_arg}'.")
                self._send_safe_reply(
                    client,
                    ev,
                    f"{BOT_REPLY_PREFIX}* — Active book set to *{book_arg}*. Send screenshots/notes freely, and type `!book clear` when done.",
                )
            return

        # Special control command: `!backfill` or `!backfill 30` triggers history pull without saving a note
        if text.lower().startswith("!backfill") or text.lower().startswith("/backfill"):
            parts = text.split()
            days = self.state.backfill_days
            if len(parts) >= 2 and parts[1].isdigit():
                days = int(parts[1])
            with self._lock:
                self._backfill_active = True
                self._backfill_cutoff_ts = time.time() - (days * 86400)
                self._backfill_pages_requested = 0
                self.state.backfill_days = days
                self.state.backfill_found = 0
                self.state.backfill_processed = 0
                self.state.backfill_skipped = 0
            self._ensure_backfill_worker()
            self._log(f"Received `{text}` command — triggering {days}-day history backfill...")
            self._trigger_history_request(anchor)
            return

        # If UI was waiting for an anchor, trigger backfill now using this message!
        if self._backfill_active and self.state.backfill_status == "waiting_for_anchor":
            self._trigger_history_request(anchor)

        with self._lock:
            if msg_id in self._seen_ids:
                return

        if ts_sec < self._min_live_ts:
            return

        has_image = bool(msg.imageMessage.ListFields())
        has_audio = bool(msg.audioMessage.ListFields())
        if not (text or has_image or has_audio):
            return

        with self._lock:
            self._seen_ids.add(msg_id)

        self._process_captured_payload(
            client=client,
            msg=msg,
            msg_id=msg_id,
            sender_id=sender_user or chat_user,
            ts_sec=ts_sec,
            msg_type_hint=str(getattr(info, "Type", "text") or "text"),
            text=text,
            is_backfill=False,
            reply_ev=ev,
        )

    def _send_safe_reply(self, client: Any, ev: Any, reply_text: str) -> None:
        """Send a loop-safe WhatsApp confirmation reply quoting the user's message."""
        if not settings.send_confirmation_reply or client is None or ev is None:
            return
        try:
            try:
                resp = client.reply_message(reply_text, quoted=ev)
            except Exception:
                resp = client.send_message(ev.Info.MessageSource.Chat, reply_text)
            sent_id = str(getattr(resp, "ID", "") or "")
            if sent_id:
                with self._lock:
                    self._bot_sent_ids.add(sent_id)
                    self._seen_ids.add(sent_id)
        except Exception as exc:
            self._log(f"Could not send WhatsApp confirmation reply: {exc}")

    def _process_captured_payload(
        self,
        *,
        client: Any,
        msg: Any,
        msg_id: str,
        sender_id: str,
        ts_sec: float,
        msg_type_hint: str,
        text: str,
        is_backfill: bool,
        reply_ev: Any = None,
    ) -> None:
        has_image = bool(msg.imageMessage.ListFields())
        has_audio = bool(msg.audioMessage.ListFields())
        iso_ts = datetime.fromtimestamp(ts_sec, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        prefix = "[Backfill] " if is_backfill else ""
        media_path: Path | None = None

        if has_audio:
            mime_type = getattr(msg.audioMessage, "mimetype", "") or "audio/ogg"
            self._log(f"{prefix}Captured voice note ({mime_type}). Downloading & transcribing...")
            try:
                audio_bytes = client.download_any(msg)
            except Exception as exc:
                self._log(f"{prefix}Could not download voice note ({exc}); skipping.")
                return
            if not audio_bytes:
                self._log(f"{prefix}Voice note download returned empty bytes; skipping.")
                return
            media_path = save_media_file(audio_bytes, msg_id, mime_type)
            structured = summarize_audio_note(
                audio_bytes,
                mime_type=mime_type,
                active_book="" if is_backfill else self._active_book,
            )
            note = ExtractedNote(
                message_id=msg_id,
                sender_id=sender_id,
                timestamp=iso_ts,
                text="",
                msg_type="audio",
            )
        elif has_image:
            mime_type = getattr(msg.imageMessage, "mimetype", "") or "image/jpeg"
            self._log(f"{prefix}Captured image ({mime_type}). Downloading & analyzing...")
            image_bytes = None
            try:
                image_bytes = client.download_any(msg)
            except Exception as exc:
                self._log(f"{prefix}Could not download older image ({exc}).")
            if image_bytes:
                media_path = save_media_file(image_bytes, msg_id, mime_type)
                structured = summarize_image_note(
                    image_bytes,
                    mime_type=mime_type,
                    caption=text,
                    active_book="" if is_backfill else self._active_book,
                )
            elif text:
                structured = summarize_note(text)
            else:
                return
            note = ExtractedNote(
                message_id=msg_id,
                sender_id=sender_id,
                timestamp=iso_ts,
                text=text,
                msg_type="image",
            )
        else:
            note = ExtractedNote(
                message_id=msg_id,
                sender_id=sender_id,
                timestamp=iso_ts,
                text=text,
                msg_type=msg_type_hint or "text",
            )
            wa_preview_title = ""
            wa_preview_desc = ""
            if hasattr(msg, "extendedTextMessage") and msg.extendedTextMessage.ListFields():
                wa_preview_title = getattr(msg.extendedTextMessage, "title", "") or ""
                wa_preview_desc = getattr(msg.extendedTextMessage, "description", "") or ""
            self._log(f"{prefix}Captured self-note ({len(text)} chars). Summarizing with {settings.llm_model}...")
            structured = summarize_note(
                note.text,
                wa_preview_title=wa_preview_title,
                wa_preview_desc=wa_preview_desc,
            )

        target_path = append_to_markdown(note, structured, media_path=media_path)

        record = {
            "timestamp": note.timestamp,
            "message_id": note.message_id,
            "msg_type": note.msg_type,
            "title": structured["title"],
            "topic": structured["topic"],
            "area_file": structured.get("book_file") or structured.get("area_file", "Inbox.md"),
            "book": structured.get("book", ""),
            "tags": structured.get("tags", []),
            "file": str(target_path),
            "source": "whatsapp_backfill" if is_backfill else "whatsapp_linked",
        }
        if media_path is not None:
            record["media_file"] = str(media_path)
        if "error" in structured:
            record["llm_error"] = structured["error"]
            self._log(f"{prefix}Saved as unprocessed fallback (LLM error: {structured['error']})")
        else:
            self._log(f"{prefix}Saved '{structured['title']}' -> {record['area_file']} & Inbox.md")

        with self._lock:
            self.state.captured_notes.appendleft(record)

        with LOG_FILE.open("a", encoding="utf-8") as lf:
            lf.write(json.dumps(record) + "\n")

        if not is_backfill and reply_ev is not None:
            self._send_safe_reply(client, reply_ev, format_confirmation_reply(structured))

    def _handle_reminder_command(
        self,
        *,
        client: Any,
        ev: Any,
        raw_text: str,
        reminder_body: str,
        msg_id: str,
        sender_id: str,
        ts_sec: float,
    ) -> None:
        self._log(f"Parsing reminder request: '{reminder_body[:80]}'...")
        try:
            reminder = parse_reminder_text(reminder_body)
        except Exception as exc:
            self._log(f"Failed to parse reminder with LLM: {exc}")
            self._send_safe_reply(
                client,
                ev,
                f"{BOT_REPLY_PREFIX}* — Could not parse reminder date/time ({str(exc)[:120]}).",
            )
            return

        sync_result = dispatch_google_reminder(reminder)
        iso_ts = datetime.fromtimestamp(ts_sec, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        note = ExtractedNote(
            message_id=msg_id,
            sender_id=sender_id,
            timestamp=iso_ts,
            text=raw_text,
            msg_type="reminder",
        )

        status_bits = []
        if sync_result.get("calendar_created"):
            status_bits.append("Google Calendar alarm")
        if sync_result.get("task_created"):
            status_bits.append("Google Tasks")
        synced_note = f" (Synced to: {', '.join(status_bits)})" if status_bits else ""
        summary_lines = [
            f"- **Due:** `{reminder['due_date']} {reminder['due_time']} ({reminder['timezone']})`{synced_note}",
        ]
        if reminder.get("notes"):
            summary_lines.append(f"- **Details:** {reminder['notes']}")

        structured = {
            "title": f"Reminder: {reminder['title']}",
            "summary": "\n".join(summary_lines),
            "topic": "tasks",
            "tags": reminder.get("tags", ["reminder"]),
            "book": "",
            "takeaways": [],
        }
        target_path = append_to_markdown(note, structured)

        record = {
            "timestamp": note.timestamp,
            "message_id": note.message_id,
            "msg_type": "reminder",
            "title": structured["title"],
            "topic": "tasks",
            "area_file": structured.get("area_file", "Areas/Tasks.md"),
            "tags": structured["tags"],
            "file": str(target_path),
            "source": "whatsapp_reminder",
            "calendar_created": bool(sync_result.get("calendar_created")),
            "task_created": bool(sync_result.get("task_created")),
        }
        with self._lock:
            self.state.captured_notes.appendleft(record)
        with LOG_FILE.open("a", encoding="utf-8") as lf:
            lf.write(json.dumps(record) + "\n")

        self._log(
            f"Reminder logged: '{reminder['title']}' for {reminder['due_date']} {reminder['due_time']} "
            f"(calendar={sync_result.get('calendar_created')}, task={sync_result.get('task_created')})"
        )
        self._send_safe_reply(client, ev, format_reminder_reply(reminder, sync_result))
