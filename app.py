import hashlib
import hmac
import json
import threading
import time
import requests
import streamlit as st
import uvicorn

from core.config import settings
from core.storage import ensure_vault, git_sync
from core.webhook import create_webhook_api
from core.whatsapp_linked import LinkedWhatsAppManager


class RemoteWhatsAppProxy:
    """Talks to the always-on headless service.py over localhost HTTP."""

    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    def snapshot(self) -> dict:
        try:
            r = requests.get(f"{self.base_url}/whatsapp/status", timeout=3)
            r.raise_for_status()
            snap = r.json()
            qr_png = None
            if snap.get("has_qr"):
                qr_resp = requests.get(f"{self.base_url}/whatsapp/qr.png", timeout=3)
                if qr_resp.status_code == 200:
                    qr_png = qr_resp.content
            snap["qr_png"] = qr_png
            return snap
        except Exception as exc:
            return {
                "status": "error",
                "qr_png": None,
                "connected_user": "",
                "last_error": f"Background service unreachable at {self.base_url}: {exc}",
                "captured_notes": [],
                "activity_log": [],
            }

    def start(self) -> None:
        requests.post(f"{self.base_url}/whatsapp/connect", timeout=5)

    def stop(self) -> None:
        requests.post(f"{self.base_url}/whatsapp/disconnect", timeout=5)

    def logout_and_reset(self) -> None:
        requests.post(f"{self.base_url}/whatsapp/reset", timeout=10)

    def start_backfill(self, days: int = 30) -> dict:
        r = requests.post(f"{self.base_url}/whatsapp/backfill", params={"days": days}, timeout=10)
        return r.json()


def _check_external_service(base_url: str) -> bool:
    try:
        r = requests.get(f"{base_url}/health", timeout=0.8)
        if r.status_code == 200:
            data = r.json()
            return bool(data.get("service") == "whatsapp-second-brain" and data.get("has_whatsapp_manager"))
    except Exception:
        pass
    return False


@st.cache_resource
def init_runtime():
    base_url = f"http://127.0.0.1:{settings.webhook_port}"
    if _check_external_service(base_url):
        return {
            "mode": "background_service",
            "base_url": base_url,
            "webhook_url": f"{base_url}/webhook",
            "wa_manager": None,
        }

    wa_manager = LinkedWhatsAppManager()
    if wa_manager.session_db.exists():
        wa_manager.start()

    api = create_webhook_api(wa_manager=wa_manager)
    config = uvicorn.Config(api, host="127.0.0.1", port=settings.webhook_port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return {
        "mode": "embedded",
        "base_url": base_url,
        "webhook_url": f"{base_url}/webhook",
        "wa_manager": wa_manager,
    }


# --- Streamlit UI ---
st.set_page_config(page_title="WhatsApp Second Brain", layout="wide")
runtime = init_runtime()
webhook_url = runtime["webhook_url"]
wa_manager = (
    RemoteWhatsAppProxy(runtime["base_url"])
    if runtime["mode"] == "background_service"
    else runtime["wa_manager"]
)
vault_path = ensure_vault()

mode_label = (
    "24/7 Background Service (`service.py`)"
    if runtime["mode"] == "background_service"
    else "Embedded Listener"
)
st.title("WhatsApp to Markdown Second Brain")
st.caption(f"Mode: {mode_label} | Vault: `{vault_path.resolve()}` | LLM: `{settings.llm_model}`")

tab_qr, tab_inbox, tab_simulator, tab_settings = st.tabs(
    [
        "WhatsApp QR Link",
        "Second Brain Viewer",
        "Local Webhook Simulator",
        "Configuration & Sync",
    ]
)

with tab_qr:
    st.subheader("Connect Personal WhatsApp via QR Code ('Message Yourself')")
    st.write(
        "Link your phone once—no Meta Business account, no webhook, and no tunnel needed. "
        "Captures **text messages**, **voice notes** (auto-transcribed), and **images/screenshots** (OCR + summary) "
        "sent inside your own **Message Yourself** chat."
    )

    col_a, col_b, col_c = st.columns([1.4, 1, 1.2])
    with col_a:
        if st.button("Connect / Show QR Code", type="primary", use_container_width=True):
            wa_manager.start()
    with col_b:
        if st.button("Disconnect", use_container_width=True):
            wa_manager.stop()
    with col_c:
        if st.button("Unlink & Reset Session", use_container_width=True):
            wa_manager.logout_and_reset()

    @st.fragment(run_every=2)
    def render_whatsapp_status():
        snap = wa_manager.snapshot()
        status = snap["status"]

        if status == "connected":
            who = snap["connected_user"] or "your WhatsApp account"
            active_book = snap.get("active_book", "")
            book_suffix = f" | Active reading session book: **`{active_book}`** (send `!book clear` when done)" if active_book else ""
            st.success(
                f"Connected to **{who}**. Send a text, voice note, or image in your **Message Yourself** chat on WhatsApp!{book_suffix}"
            )
        elif status == "qr_ready":
            st.info(
                "**Scan this QR code with your phone:** Open WhatsApp → **Settings** → "
                "**Linked Devices** → **Link a Device**."
            )
            if snap["qr_png"]:
                st.image(snap["qr_png"], width=280, caption="Refreshes automatically when WhatsApp rotates the QR")
        elif status == "connecting":
            st.info("Connecting to WhatsApp and waiting for QR code or saved session...")
        elif status == "logged_out":
            st.warning(
                "WhatsApp session was logged out from your phone. Click **Unlink & Reset Session**, then **Connect / Show QR Code**."
            )
        elif status == "error":
            st.error(f"WhatsApp connection error: {snap['last_error']}")
        else:
            st.warning("Not connected yet. Click **Connect / Show QR Code** above to pair your phone.")

        if snap.get("captured_notes"):
            st.markdown("### Recently Captured Notes")
            for rec in snap["captured_notes"][:10]:
                tags = " ".join(f"#{t.lstrip('#')}" for t in rec.get("tags", []))
                kind = rec.get("msg_type", "text")
                dest = rec.get("area_file", f"Areas/{rec['topic']}.md")
                line = f"- **[{kind}] {rec['title']}** (`{dest}`) — {rec['timestamp']} {tags}"
                if rec.get("llm_error"):
                    line += f" *(fallback: {rec['llm_error']})*"
                st.markdown(line)

        bf_status = snap.get("backfill_status", "idle")
        if bf_status != "idle":
            st.markdown("### History Backfill Progress")
            bf_msg = snap.get("backfill_message", "")
            found = snap.get("backfill_found", 0)
            processed = snap.get("backfill_processed", 0)
            skipped = snap.get("backfill_skipped", 0)
            if bf_status == "waiting_for_anchor":
                st.info(bf_msg)
            elif bf_status in {"syncing", "processing"}:
                st.info(f"{bf_msg} (Found: {found} | Categorized: {processed} | Skipped: {skipped})")
                if found > 0:
                    st.progress(min(1.0, processed / found))
            elif bf_status == "done":
                st.success(bf_msg or f"Backfill complete ({processed} notes categorized).")
            elif bf_status == "error":
                st.error(bf_msg)

        with st.expander("Live Connection Activity Log", expanded=(status in {"connecting", "qr_ready", "error"})):
            if snap.get("activity_log"):
                st.code("\n".join(snap["activity_log"][:25]), language="text")
            else:
                st.caption("No activity yet.")

    render_whatsapp_status()

    st.divider()
    st.subheader("Backfill Past 'Message Yourself' Notes")
    st.caption(
        "Pull and categorize past notes from your phone (you can also type `!backfill 30` "
        "directly inside your WhatsApp 'Message Yourself' chat anytime)."
    )
    bf_col1, bf_col2 = st.columns([1, 2])
    with bf_col1:
        bf_days = st.number_input("Days to look back", min_value=1, max_value=365, value=30, step=5)
    with bf_col2:
        st.write("")
        st.write("")
        if st.button("Backfill Past Messages from Phone", type="secondary", use_container_width=True):
            res = wa_manager.start_backfill(days=int(bf_days))
            if res.get("status") == "error":
                st.error(res.get("message", "Backfill failed"))
            else:
                st.info(res.get("message", "Backfill started"))

with tab_inbox:
    header_col, refresh_col = st.columns([5, 1])
    with header_col:
        st.subheader("Captured Markdown Notes")
    with refresh_col:
        if st.button("Refresh Notes", use_container_width=True):
            st.rerun()

    md_files = sorted(vault_path.rglob("*.md"))
    if not md_files:
        st.info("No Markdown notes captured yet. Link WhatsApp or use the Simulator tab.")
    else:
        selected_file = st.selectbox(
            "Select Markdown File",
            options=md_files,
            format_func=lambda p: str(p.relative_to(vault_path)),
        )
        if selected_file:
            st.markdown(selected_file.read_text(encoding="utf-8"))

    media_dir = vault_path / "Media"
    media_images = sorted(
        [p for p in media_dir.glob("*") if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}],
        reverse=True,
    )
    if media_images:
        with st.expander(f"Captured Images ({len(media_images)})"):
            cols = st.columns(3)
            for idx, img_path in enumerate(media_images[:9]):
                with cols[idx % 3]:
                    st.image(str(img_path), caption=img_path.name, use_container_width=True)

with tab_simulator:
    st.subheader("Test Summarization & Markdown Storage Locally")
    sim_sender = st.text_input("Simulated Sender Phone", value=settings.allowed_sender_phone or "14155550199")
    sim_text = st.text_area(
        "WhatsApp Note Text",
        value="Idea for weekend project: build an MCP server that queries my local Markdown second brain using embeddings.",
    )
    if st.button("Send Mock Webhook POST", type="primary"):
        mock_payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "messages": [
                                    {
                                        "from": sim_sender,
                                        "id": f"wamid.mock.{int(time.time())}",
                                        "timestamp": str(int(time.time())),
                                        "type": "text",
                                        "text": {"body": sim_text},
                                    }
                                ]
                            },
                        }
                    ]
                }
            ],
        }
        try:
            raw_body = json.dumps(mock_payload).encode("utf-8")
            headers = {"Content-Type": "application/json"}
            if settings.whatsapp_app_secret:
                sig = hmac.new(
                    settings.whatsapp_app_secret.encode("utf-8"),
                    raw_body,
                    hashlib.sha256,
                ).hexdigest()
                headers["X-Hub-Signature-256"] = f"sha256={sig}"
            r = requests.post(webhook_url, data=raw_body, headers=headers, timeout=45)
            st.success(f"Webhook responded {r.status_code}: {r.json()}")
        except Exception as e:
            st.error(f"Webhook call failed: {e}")

with tab_settings:
    st.subheader("Active Runtime Settings")
    api_key_set = bool(settings.llm_api_key and settings.llm_api_key != "your_gemini_api_key_here")
    st.json(
        {
            "runtime_mode": runtime["mode"],
            "llm_base_url": settings.llm_base_url,
            "llm_model": settings.llm_model,
            "llm_api_key_configured": api_key_set,
            "whatsapp_session_db": str(settings.whatsapp_session_db),
            "allowed_sender_phone": settings.allowed_sender_phone,
            "webhook_port": settings.webhook_port,
            "auto_git_commit": settings.auto_git_commit,
            "send_confirmation_reply": settings.send_confirmation_reply,
            "user_timezone": settings.user_timezone,
            "google_reminders_configured": bool(settings.google_reminder_webhook_url),
        }
    )
    if not api_key_set:
        st.warning("Your `LLM_API_KEY` in `.env` still looks like a placeholder. Notes will save as unprocessed until you add your Gemini API key.")

    if st.button("Run Git Commit Sync Now"):
        ok, msg = git_sync(vault_path, "Manual sync from Streamlit")
        if ok:
            st.success(msg)
        else:
            st.warning(msg)
