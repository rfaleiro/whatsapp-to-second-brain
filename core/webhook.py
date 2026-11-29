import json
from pathlib import Path
from typing import Any
from fastapi import FastAPI, HTTPException, Query, Request, Response

from core.config import settings
from core.filter import extract_self_messages
from core.security import verify_meta_signature
from core.storage import append_to_markdown
from core.summarizer import summarize_note

LOG_FILE = Path("./logs/webhook_events.jsonl")
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)


def process_webhook_payload(payload: dict) -> list[dict]:
    notes = extract_self_messages(
        payload=payload,
        allowed_phone=settings.allowed_sender_phone,
        allowed_bsuid=settings.allowed_sender_bsuid,
    )
    results = []
    for note in notes:
        structured = summarize_note(note.text)
        target_path = append_to_markdown(note, structured)
        record = {
            "timestamp": note.timestamp,
            "message_id": note.message_id,
            "title": structured["title"],
            "topic": structured["topic"],
            "file": str(target_path),
        }
        results.append(record)
        with LOG_FILE.open("a", encoding="utf-8") as lf:
            lf.write(json.dumps(record) + "\n")
    return results


def create_webhook_api(wa_manager: Any | None = None) -> FastAPI:
    api = FastAPI(title="WhatsApp Second Brain Service")

    @api.get("/health")
    async def health():
        return {
            "status": "ok",
            "service": "whatsapp-second-brain",
            "has_whatsapp_manager": wa_manager is not None,
        }

    @api.get("/webhook")
    async def verify_webhook(
        hub_mode: str = Query(None, alias="hub.mode"),
        hub_token: str = Query(None, alias="hub.verify_token"),
        hub_challenge: str = Query(None, alias="hub.challenge"),
    ):
        if hub_mode == "subscribe" and hub_token == settings.whatsapp_verify_token:
            return Response(content=hub_challenge, media_type="text/plain")
        raise HTTPException(status_code=403, detail="Verification token mismatch")

    @api.post("/webhook")
    async def receive_webhook(request: Request):
        raw_body = await request.body()
        sig = request.headers.get("X-Hub-Signature-256")
        if not verify_meta_signature(raw_body, sig, settings.whatsapp_app_secret):
            raise HTTPException(status_code=401, detail="Invalid signature")

        payload = json.loads(raw_body.decode("utf-8"))
        processed = process_webhook_payload(payload)
        return {"status": "ok", "processed_count": len(processed)}

    if wa_manager is not None:

        @api.get("/whatsapp/status")
        async def whatsapp_status():
            snap = wa_manager.snapshot()
            has_qr = bool(snap.pop("qr_png", None))
            snap["has_qr"] = has_qr
            return snap

        @api.get("/whatsapp/qr.png")
        async def whatsapp_qr():
            snap = wa_manager.snapshot()
            qr_png = snap.get("qr_png")
            if not qr_png:
                raise HTTPException(status_code=404, detail="No active QR code")
            return Response(content=qr_png, media_type="image/png")

        @api.post("/whatsapp/connect")
        async def whatsapp_connect():
            wa_manager.start()
            return {"status": "starting"}

        @api.post("/whatsapp/disconnect")
        async def whatsapp_disconnect():
            wa_manager.stop()
            return {"status": "disconnected"}

        @api.post("/whatsapp/reset")
        async def whatsapp_reset():
            wa_manager.logout_and_reset()
            return {"status": "reset"}

        @api.post("/whatsapp/backfill")
        async def whatsapp_backfill(days: int = Query(30, ge=1, le=365)):
            return wa_manager.start_backfill(days=days)

    return api
