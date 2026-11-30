from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

from core.config import settings
from core.summarizer import _call_openai_chat

REMINDER_CMD_RE = re.compile(
    r"^[!/](?:remind(?:\s+me)?|lembrar(?:-me)?|lembrete)\b[\s:,-]*(.*)$",
    re.IGNORECASE | re.DOTALL,
)

REMINDER_SYSTEM_PROMPT = """You are a precise reminder and task scheduling parser.
Given the user's current local date/time/timezone and a natural-language reminder request (in English or Portuguese), extract:
1. "title": Clean, concise action title without date/time filler (e.g., "Call the dentist", "Pagar aluguel").
2. "due_date": Exact target date in YYYY-MM-DD format in the user's local timezone.
3. "due_time": Exact 24-hour target time in HH:MM format (e.g., "15:00", "09:30"). If the user did not specify a time, default to "09:00".
4. "duration_minutes": Integer event duration in minutes (default 15 unless the user specifies longer).
5. "alert_minutes_before": Integer minutes before the target time to ring the alarm (default 0 so the alarm rings right at due_time; use e.g. 10 or 15 only if the user asks for advance notice).
6. "notes": Brief helpful context or original details (or empty string).
7. "tags": 1-3 lowercase tags without '#' (always include "reminder").

Respond strictly as valid JSON with keys: title, due_date, due_time, duration_minutes, alert_minutes_before, notes, tags."""


def extract_reminder_command(text: str) -> str | None:
    """Return the reminder body if text starts with `!remind me` / `!remind` / `!lembrar`, else None."""
    stripped = (text or "").strip()
    m = REMINDER_CMD_RE.match(stripped)
    if not m:
        return None
    return m.group(1).strip()


def _get_local_now(tz_name: str | None = None) -> tuple[datetime, str]:
    target_tz = (tz_name or settings.user_timezone or "").strip()
    if target_tz:
        try:
            zi = ZoneInfo(target_tz)
            return datetime.now(zi), target_tz
        except Exception:
            pass
    local_now = datetime.now().astimezone()
    return local_now, str(local_now.tzinfo or "UTC")


def parse_reminder_text(raw_request: str, now_override: datetime | None = None) -> dict:
    """Use Gemini to parse natural-language date/time and action into a structured reminder."""
    if now_override is not None:
        now = now_override
        tz_label = str(now.tzinfo or settings.user_timezone or "UTC")
    else:
        now, tz_label = _get_local_now()

    user_prompt = (
        f"Current local datetime: {now.strftime('%Y-%m-%d %H:%M')} ({now.strftime('%A')})\n"
        f"Timezone: {tz_label}\n"
        f"Reminder request: {raw_request}"
    )

    parsed = _call_openai_chat(
        [
            {"role": "system", "content": REMINDER_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]
    )

    title = (parsed.get("title") or raw_request).strip()[:160]
    due_date = str(parsed.get("due_date") or now.strftime("%Y-%m-%d")).strip()
    due_time = str(parsed.get("due_time") or "09:00").strip()

    # Validate date/time strictly so downstream Calendar/Tasks APIs never get malformed values
    try:
        dt_naive = datetime.strptime(f"{due_date} {due_time}", "%Y-%m-%d %H:%M")
    except ValueError:
        try:
            dt_naive = datetime.strptime(f"{due_date} 09:00", "%Y-%m-%d %H:%M")
            due_time = "09:00"
        except ValueError:
            dt_naive = (now + timedelta(hours=1)).replace(tzinfo=None, second=0, microsecond=0)
            due_date = dt_naive.strftime("%Y-%m-%d")
            due_time = dt_naive.strftime("%H:%M")

    start_dt = dt_naive.replace(tzinfo=now.tzinfo)
    try:
        duration_min = max(5, min(int(parsed.get("duration_minutes") or 15), 480))
    except (TypeError, ValueError):
        duration_min = 15
    try:
        alert_min = max(0, min(int(parsed.get("alert_minutes_before") or 0), 10080))
    except (TypeError, ValueError):
        alert_min = 0

    end_dt = start_dt + timedelta(minutes=duration_min)
    tags = [str(t).strip().lstrip("#").lower() for t in (parsed.get("tags") or []) if str(t).strip()]
    if "reminder" not in tags:
        tags.insert(0, "reminder")

    return {
        "title": title,
        "due_date": due_date,
        "due_time": due_time,
        "timezone": tz_label,
        "start_iso": start_dt.isoformat(),
        "end_iso": end_dt.isoformat(),
        "duration_minutes": duration_min,
        "alert_minutes_before": alert_min,
        "notes": str(parsed.get("notes") or "").strip(),
        "tags": tags[:4],
    }


def dispatch_google_reminder(reminder: dict) -> dict:
    """POST a parsed reminder to the user's Google Apps Script Web App (Calendar alarm + Google Task)."""
    url = (settings.google_reminder_webhook_url or "").strip()
    if not url:
        return {
            "ok": False,
            "configured": False,
            "calendar_created": False,
            "task_created": False,
            "error": "GOOGLE_REMINDER_WEBHOOK_URL is not configured in .env",
        }

    payload = {
        "secret": settings.google_reminder_secret,
        "title": reminder["title"],
        "due_date": reminder["due_date"],
        "due_time": reminder["due_time"],
        "start_iso": reminder["start_iso"],
        "end_iso": reminder["end_iso"],
        "timezone": reminder["timezone"],
        "alert_minutes_before": reminder["alert_minutes_before"],
        "notes": reminder.get("notes", ""),
    }

    try:
        resp = requests.post(url, json=payload, timeout=25, allow_redirects=True)
        resp.raise_for_status()
        data = resp.json()
        return {
            "ok": bool(data.get("ok")),
            "configured": True,
            "calendar_created": bool(data.get("calendar_created")),
            "task_created": bool(data.get("task_created")),
            "calendar_error": str(data.get("calendar_error") or ""),
            "task_error": str(data.get("task_error") or ""),
            "error": str(data.get("error") or ""),
        }
    except Exception as exc:
        return {
            "ok": False,
            "configured": True,
            "calendar_created": False,
            "task_created": False,
            "error": str(exc),
        }
