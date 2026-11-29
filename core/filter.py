from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass
class ExtractedNote:
    message_id: str
    sender_id: str
    timestamp: str
    text: str
    msg_type: str


def normalize_phone(phone: str) -> str:
    return "".join(ch for ch in phone if ch.isdigit())


def extract_self_messages(
    payload: dict[str, Any],
    allowed_phone: str,
    allowed_bsuid: str = "",
) -> list[ExtractedNote]:
    """
    Parse Meta WhatsApp Cloud API webhook JSON (Graph API v26.0+)
    and isolate text/caption messages sent by the user's own number or BSUID.
    """
    notes: list[ExtractedNote] = []
    target_phone = normalize_phone(allowed_phone)

    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            messages = value.get("messages", [])

            for msg in messages:
                sender_phone = normalize_phone(msg.get("from", ""))
                sender_bsuid = msg.get("from_user_id", "")

                phone_match = bool(target_phone and sender_phone == target_phone)
                bsuid_match = bool(allowed_bsuid and sender_bsuid == allowed_bsuid)

                if not (phone_match or bsuid_match):
                    continue

                msg_type = msg.get("type", "unknown")
                text_body = ""

                if msg_type == "text":
                    text_body = msg.get("text", {}).get("body", "").strip()
                elif msg_type in {"image", "video", "document"}:
                    text_body = msg.get(msg_type, {}).get("caption", "").strip()

                if not text_body:
                    continue

                raw_ts = msg.get("timestamp")
                if raw_ts and str(raw_ts).isdigit():
                    iso_ts = datetime.fromtimestamp(int(raw_ts), tz=timezone.utc).strftime(
                        "%Y-%m-%d %H:%M UTC"
                    )
                else:
                    iso_ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

                notes.append(
                    ExtractedNote(
                        message_id=msg.get("id", "unknown"),
                        sender_id=sender_phone or sender_bsuid,
                        timestamp=iso_ts,
                        text=text_body,
                        msg_type=msg_type,
                    )
                )

    return notes
