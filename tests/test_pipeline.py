import hashlib
import hmac
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.config import settings
from core.filter import ExtractedNote, extract_self_messages
from core.links import build_link_context_block, extract_urls, fetch_url_context
from core.reminders import dispatch_google_reminder, extract_reminder_command, parse_reminder_text
from core.security import verify_meta_signature
from core.storage import append_to_markdown, resolve_category, save_media_file, slugify_book_filename
from core.summarizer import summarize_audio_note, summarize_image_note, summarize_note
from core.webhook import create_webhook_api
from core.whatsapp_linked import (
    extract_jid_user,
    format_confirmation_reply,
    format_reminder_reply,
    is_bot_reply_text,
    is_self_chat_message,
    is_self_conversation,
    normalize_timestamp_seconds,
    render_qr_png,
)


class TestSecurity(unittest.TestCase):
    def test_empty_secret_allows_dev_mode(self):
        self.assertTrue(verify_meta_signature(b"{}", None, ""))

    def test_valid_signature(self):
        body = b'{"hello":"world"}'
        secret = "top_secret"
        sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        self.assertTrue(verify_meta_signature(body, sig, secret))

    def test_invalid_signature(self):
        self.assertFalse(verify_meta_signature(b"{}", "sha256=deadbeef", "top_secret"))
        self.assertFalse(verify_meta_signature(b"{}", None, "top_secret"))


class TestFilter(unittest.TestCase):
    def test_filters_only_allowed_sender(self):
        payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {
                                        "from": "+1 (415) 555-0199",
                                        "id": "wamid.1",
                                        "timestamp": "1732640000",
                                        "type": "text",
                                        "text": {"body": "My self note"},
                                    },
                                    {
                                        "from": "14155550100",
                                        "id": "wamid.2",
                                        "timestamp": "1732640001",
                                        "type": "text",
                                        "text": {"body": "Someone else"},
                                    },
                                    {
                                        "from": "",
                                        "from_user_id": "bsuid-123",
                                        "id": "wamid.3",
                                        "timestamp": "1732640002",
                                        "type": "image",
                                        "image": {"caption": "Whiteboard diagram"},
                                    },
                                ]
                            }
                        }
                    ]
                }
            ]
        }
        notes = extract_self_messages(payload, allowed_phone="14155550199", allowed_bsuid="bsuid-123")
        self.assertEqual(len(notes), 2)
        self.assertEqual(notes[0].text, "My self note")
        self.assertEqual(notes[1].text, "Whiteboard diagram")


class TestSummarizerAndStorage(unittest.TestCase):
    def test_summarize_fallback_when_llm_offline(self):
        with patch("core.summarizer.requests.post", side_effect=ConnectionError("offline")):
            result = summarize_note("Remember to test Ollama")
        self.assertEqual(result["title"], "Unprocessed WhatsApp Note")
        self.assertEqual(result["topic"], "inbox")
        self.assertIn("unprocessed", result["tags"])

    def test_summarize_fails_over_on_503(self):
        class FakeResp:
            def __init__(self, status_code, body):
                self.status_code = status_code
                self._body = body
                self.text = json.dumps(body)

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

            def json(self):
                return self._body

        calls = []

        def fake_post(url, headers=None, json=None, timeout=25):
            calls.append(json["model"])
            if json["model"] == "primary-model":
                return FakeResp(503, {"error": "high demand"})
            return FakeResp(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "content": '{"title":"Fallback Note","summary":"Worked","topic":"ideas","tags":["ok"]}'
                            }
                        }
                    ]
                },
            )

        orig_model = settings.llm_model
        orig_fb = settings.llm_fallback_model
        try:
            settings.llm_model = "primary-model"
            settings.llm_fallback_model = "backup-model"
            with patch("core.summarizer.requests.post", side_effect=fake_post), patch("core.summarizer.time.sleep"):
                result = summarize_note("Test note")
        finally:
            settings.llm_model = orig_model
            settings.llm_fallback_model = orig_fb

        self.assertEqual(result["title"], "Fallback Note")
        self.assertEqual(result["topic"], "ideas")
        self.assertIn("backup-model", calls)

    def test_append_to_markdown_writes_inbox_and_topic(self):
        with TemporaryDirectory() as tmpdir:
            orig_dir = settings.second_brain_dir
            try:
                settings.second_brain_dir = Path(tmpdir)
                note = ExtractedNote(
                    message_id="wamid.test",
                    sender_id="14155550199",
                    timestamp="2026-11-26 19:00 UTC",
                    text="Build an MCP server for Markdown notes.",
                    msg_type="text",
                )
                structured = {
                    "title": "MCP Server Weekend Idea",
                    "summary": "- Build an MCP server querying local Markdown notes.",
                    "topic": "ideas",
                    "tags": ["mcp", "second-brain"],
                }
                inbox_path = append_to_markdown(note, structured)
                self.assertTrue(inbox_path.exists())
                self.assertIn("MCP Server Weekend Idea", inbox_path.read_text(encoding="utf-8"))

                area_path = Path(tmpdir) / "Areas" / "Ideas.md"
                self.assertTrue(area_path.exists())
                self.assertIn("#mcp #second-brain", area_path.read_text(encoding="utf-8"))

                monthly_path = Path(tmpdir) / "Monthly" / "2026-11.md"
                self.assertTrue(monthly_path.exists())
                self.assertIn("MCP Server Weekend Idea", monthly_path.read_text(encoding="utf-8"))

                index_path = Path(tmpdir) / "00_INDEX.md"
                self.assertTrue(index_path.exists())
                index_text = index_path.read_text(encoding="utf-8")
                self.assertIn("2026-11-26", index_text)
                self.assertIn("Areas/Ideas.md", index_text)
            finally:
                settings.second_brain_dir = orig_dir


class TestWebhookAPI(unittest.TestCase):
    def test_webhook_verify_and_receive(self):
        api = create_webhook_api()
        client = TestClient(api)

        ok = client.get(
            "/webhook",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": settings.whatsapp_verify_token,
                "hub.challenge": "12345",
            },
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.text, "12345")

        bad = client.get(
            "/webhook",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "wrong",
                "hub.challenge": "12345",
            },
        )
        self.assertEqual(bad.status_code, 403)

        with TemporaryDirectory() as tmpdir:
            orig_dir = settings.second_brain_dir
            orig_phone = settings.allowed_sender_phone
            orig_secret = settings.whatsapp_app_secret
            try:
                settings.second_brain_dir = Path(tmpdir)
                settings.allowed_sender_phone = "14155550199"
                settings.whatsapp_app_secret = "test_secret"

                payload = {
                    "object": "whatsapp_business_account",
                    "entry": [
                        {
                            "changes": [
                                {
                                    "field": "messages",
                                    "value": {
                                        "messages": [
                                            {
                                                "from": "14155550199",
                                                "id": "wamid.live.1",
                                                "timestamp": "1732640000",
                                                "type": "text",
                                                "text": {"body": "Test end-to-end webhook note"},
                                            }
                                        ]
                                    },
                                }
                            ]
                        }
                    ],
                }
                raw = json.dumps(payload).encode("utf-8")

                # Missing signature -> 401
                unauth = client.post("/webhook", content=raw, headers={"Content-Type": "application/json"})
                self.assertEqual(unauth.status_code, 401)

                # Valid signature -> 200 & writes note
                sig = "sha256=" + hmac.new(b"test_secret", raw, hashlib.sha256).hexdigest()
                with patch("core.webhook.summarize_note", return_value={
                    "title": "Webhook E2E Note",
                    "summary": "Verified end-to-end webhook processing.",
                    "topic": "tech",
                    "tags": ["webhook", "test"],
                }):
                    res = client.post(
                        "/webhook",
                        content=raw,
                        headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
                    )
                self.assertEqual(res.status_code, 200)
                self.assertEqual(res.json(), {"status": "ok", "processed_count": 1})
                self.assertTrue((Path(tmpdir) / "Inbox.md").exists())
                self.assertTrue((Path(tmpdir) / "Areas" / "Tech_and_AI.md").exists())
                self.assertTrue((Path(tmpdir) / "00_INDEX.md").exists())
            finally:
                settings.second_brain_dir = orig_dir
                settings.allowed_sender_phone = orig_phone
                settings.whatsapp_app_secret = orig_secret


class TestLinkedWhatsAppHelpers(unittest.TestCase):
    def test_self_chat_allows_message_yourself_by_phone_or_lid(self):
        my_ids = {"14155550199", "998877665544"}
        self.assertTrue(
            is_self_chat_message(
                is_from_me=True,
                is_group=False,
                chat_user="14155550199",
                sender_user="14155550199",
                my_users=my_ids,
            )
        )
        # LID-addressed self chat
        self.assertTrue(
            is_self_chat_message(
                is_from_me=True,
                is_group=False,
                chat_user="998877665544",
                sender_user="14155550199",
                my_users=my_ids,
            )
        )

    def test_self_chat_rejects_other_chats_and_groups(self):
        my_ids = {"14155550199"}
        # Outgoing message to someone else must be ignored
        self.assertFalse(
            is_self_chat_message(
                is_from_me=True,
                is_group=False,
                chat_user="14155550999",
                sender_user="14155550199",
                my_users=my_ids,
            )
        )
        # Incoming message from someone else must be ignored
        self.assertFalse(
            is_self_chat_message(
                is_from_me=False,
                is_group=False,
                chat_user="14155550199",
                sender_user="14155550999",
                my_users=my_ids,
            )
        )
        # Group message must be ignored
        self.assertFalse(
            is_self_chat_message(
                is_from_me=True,
                is_group=True,
                chat_user="120363000000000000",
                sender_user="14155550199",
                my_users=my_ids,
            )
        )

    def test_timestamp_normalization_and_qr_png(self):
        self.assertAlmostEqual(normalize_timestamp_seconds(1732640000), 1732640000.0)
        self.assertAlmostEqual(normalize_timestamp_seconds(1732640000000), 1732640000.0)
        png = render_qr_png("whatsapp-qr-test")
        self.assertTrue(png.startswith(b"\x89PNG"))

    def test_history_sync_self_conversation_matching(self):
        self.assertEqual(extract_jid_user("14155550199:12@s.whatsapp.net"), "14155550199")
        my_ids = {"14155550199", "9988776655"}
        self.assertTrue(is_self_conversation(["14155550199@s.whatsapp.net"], my_ids))
        self.assertTrue(is_self_conversation(["9988776655@lid"], my_ids))
        self.assertFalse(is_self_conversation(["14155550100@s.whatsapp.net"], my_ids))
        self.assertFalse(is_self_conversation(["14155550199@g.us"], my_ids))


class TestMultimodalAndServiceAPI(unittest.TestCase):
    def test_summarize_audio_and_image_notes(self):
        with patch(
            "core.summarizer._call_gemini_native_multimodal",
            return_value={
                "title": "Ideia por áudio",
                "summary": "Comprar livro sobre sistemas distribuídos.",
                "transcript": "Lembrar de comprar o livro sobre sistemas distribuídos.",
                "topic": "reading",
                "tags": ["livros"],
            },
        ), patch("core.summarizer._is_gemini_endpoint", return_value=True):
            res = summarize_audio_note(b"fake-ogg-bytes", mime_type="audio/ogg; codecs=opus")
        self.assertEqual(res["title"], "Ideia por áudio")
        self.assertIn("voice", res["tags"])
        self.assertIn("sistemas distribuídos", res["transcript"])

        with patch(
            "core.summarizer._call_openai_chat",
            return_value={
                "title": "Whiteboard Architecture",
                "summary": "Diagram showing API gateway and queue.",
                "extracted_text": "API -> Queue -> Worker",
                "topic": "tech",
                "tags": ["architecture"],
            },
        ):
            img_res = summarize_image_note(b"fake-jpg", mime_type="image/jpeg", caption="Meeting board")
        self.assertEqual(img_res["title"], "Whiteboard Architecture")
        self.assertIn("image", img_res["tags"])
        self.assertEqual(img_res["extracted_text"], "API -> Queue -> Worker")

    def test_save_media_and_markdown_transcript_and_image(self):
        with TemporaryDirectory() as tmpdir:
            orig_dir = settings.second_brain_dir
            try:
                settings.second_brain_dir = Path(tmpdir)
                img_path = save_media_file(b"\x89PNGfake", "MSG123", "image/png")
                self.assertTrue(img_path.exists())
                self.assertEqual(img_path.suffix, ".png")

                note = ExtractedNote(
                    message_id="MSG123",
                    sender_id="14155550199",
                    timestamp="2026-11-27 20:30 UTC",
                    text="Whiteboard photo",
                    msg_type="image",
                )
                structured = {
                    "title": "Sprint Diagram",
                    "summary": "Key architecture blocks.",
                    "extracted_text": "Client -> Server",
                    "topic": "tech",
                    "tags": ["image", "tech"],
                }
                inbox_path = append_to_markdown(note, structured, media_path=img_path)
                inbox_text = inbox_path.read_text(encoding="utf-8")
                self.assertIn("![Captured image](Media/", inbox_text)
                self.assertIn("Extracted Text (OCR)", inbox_text)

                area_text = (Path(tmpdir) / "Areas" / "Tech_and_AI.md").read_text(encoding="utf-8")
                self.assertIn("![Captured image](../Media/", area_text)
                self.assertEqual(resolve_category("reading"), ("reading_and_learning", "Reading_and_Learning"))
                self.assertEqual(resolve_category("unknown-slug"), ("inbox", "Inbox"))
            finally:
                settings.second_brain_dir = orig_dir

    def test_service_control_endpoints(self):
        class FakeManager:
            def __init__(self):
                self.started = False

            def snapshot(self):
                return {
                    "status": "qr_ready",
                    "qr_png": b"\x89PNGtest",
                    "connected_user": "",
                    "last_error": "",
                    "captured_notes": [],
                    "activity_log": ["ready"],
                }

            def start(self):
                self.started = True

            def stop(self):
                self.started = False

            def logout_and_reset(self):
                self.started = False

            def start_backfill(self, days=30):
                return {"status": "syncing", "days": days}

        mgr = FakeManager()
        client = TestClient(create_webhook_api(wa_manager=mgr))

        health = client.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertTrue(health.json()["has_whatsapp_manager"])

        status = client.get("/whatsapp/status")
        self.assertEqual(status.status_code, 200)
        self.assertTrue(status.json()["has_qr"])
        self.assertNotIn("qr_png", status.json())

        qr = client.get("/whatsapp/qr.png")
        self.assertEqual(qr.status_code, 200)
        self.assertEqual(qr.content, b"\x89PNGtest")

        conn = client.post("/whatsapp/connect")
        self.assertEqual(conn.status_code, 200)
        self.assertTrue(mgr.started)

        bf = client.post("/whatsapp/backfill", params={"days": 30})
        self.assertEqual(bf.status_code, 200)
        self.assertEqual(bf.json(), {"status": "syncing", "days": 30})

    def test_link_extraction_enrichment_and_bookmarks_category(self):
        urls = extract_urls("Check this out: https://example.com/ai-guide. And https://youtu.be/abc123!")
        self.assertEqual(urls, ["https://example.com/ai-guide", "https://youtu.be/abc123"])
        # Private/localhost URLs must be rejected
        self.assertEqual(fetch_url_context("http://127.0.0.1:8010/health"), {})

        class FakeHtmlResp:
            status_code = 200
            headers = {"Content-Type": "text/html; charset=utf-8"}
            text = (
                "<html><head><title>Python Agents Guide</title>"
                "<meta property='og:description' content='How to build local AI agents.'></head>"
                "<body><article>Building local AI agents with Python and Gemini makes personal workflows fast and reliable for everyday notes.</article></body></html>"
            )

        with patch("core.links.requests.get", return_value=FakeHtmlResp()):
            block = build_link_context_block(
                "https://example.com/ai-guide",
                wa_preview_title="Preview Title",
                wa_preview_desc="Preview Desc",
            )
        self.assertIn("WhatsApp Embedded Link Preview", block)
        self.assertIn("Python Agents Guide", block)
        self.assertIn("How to build local AI agents.", block)
        self.assertEqual(resolve_category("bookmarks"), ("bookmarks_and_links", "Bookmarks_and_Links"))
        self.assertEqual(resolve_category("reels"), ("bookmarks_and_links", "Bookmarks_and_Links"))

    def test_book_screenshot_filing_into_books_folder(self):
        self.assertEqual(slugify_book_filename("Hábitos Atômicos"), "Habitos_Atomicos")
        self.assertEqual(slugify_book_filename("Thinking, Fast and Slow"), "Thinking_Fast_And_Slow")

        with patch(
            "core.summarizer._call_openai_chat",
            return_value={
                "title": "Systems Beat Goals",
                "summary": "From Atomic Habits: focus on daily systems rather than one-time goals.",
                "extracted_text": "You do not rise to the level of your goals. You fall to the level of your systems.",
                "topic": "reading_and_learning",
                "tags": ["habits", "book"],
                "book": "Atomic Habits",
            },
        ):
            structured = summarize_image_note(b"fake-img", mime_type="image/jpeg", caption="Atomic Habits")

        self.assertEqual(structured["book"], "Atomic Habits")
        self.assertEqual(structured["topic"], "reading_and_learning")

        with TemporaryDirectory() as tmpdir:
            orig_dir = settings.second_brain_dir
            try:
                settings.second_brain_dir = Path(tmpdir)
                img_path = save_media_file(b"\x89PNGbook", "BOOK1", "image/png")
                note = ExtractedNote(
                    message_id="BOOK1",
                    sender_id="14155550199",
                    timestamp="2026-11-27 21:40 UTC",
                    text="Atomic Habits",
                    msg_type="image",
                )
                append_to_markdown(note, structured, media_path=img_path)

                book_file = Path(tmpdir) / "Books" / "Atomic_Habits.md"
                self.assertTrue(book_file.exists())
                book_text = book_file.read_text(encoding="utf-8")
                self.assertIn("# Book Notes — Atomic Habits", book_text)
                self.assertIn("- **Book:** `Atomic Habits`", book_text)
                self.assertIn("fall to the level of your systems", book_text)

                reading_file = Path(tmpdir) / "Areas" / "Reading_and_Learning.md"
                self.assertTrue(reading_file.exists())

                index_text = (Path(tmpdir) / "00_INDEX.md").read_text(encoding="utf-8")
                self.assertIn("`Books/Atomic_Habits.md`", index_text)
            finally:
                settings.second_brain_dir = orig_dir

    def test_confirmation_reply_format_and_loop_guard(self):
        structured = {
            "title": "Systems Beat Goals",
            "summary": "Daily habits compound.",
            "area_file": "Areas/Reading_and_Learning.md",
            "book_file": "Books/Atomic_Habits.md",
            "book": "Atomic Habits",
            "tags": ["habits", "book"],
            "takeaways": [
                "Takeaway 1",
                "Takeaway 2",
                "Takeaway 3",
                "Takeaway 4",
                "Takeaway 5",
                "Takeaway 6 should be trimmed",
            ],
        }
        reply = format_confirmation_reply(structured)
        self.assertTrue(is_bot_reply_text(reply))
        self.assertFalse(is_bot_reply_text("Regular user note"))
        self.assertIn("Books/Atomic_Habits.md", reply)
        self.assertIn("5. Takeaway 5", reply)
        self.assertNotIn("Takeaway 6", reply)

    def test_reminder_command_parsing_dispatch_and_reply(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        self.assertEqual(
            extract_reminder_command("!remind me tomorrow at 3pm call dentist"),
            "tomorrow at 3pm call dentist",
        )
        self.assertEqual(extract_reminder_command("!remind Friday pay rent"), "Friday pay rent")
        self.assertEqual(extract_reminder_command("!lembrar amanhã às 10h médico"), "amanhã às 10h médico")
        self.assertEqual(extract_reminder_command("!remind me"), "")
        self.assertIsNone(extract_reminder_command("Just a normal note about reminders"))

        fake_now = datetime(2026, 11, 29, 18, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
        with patch(
            "core.reminders._call_openai_chat",
            return_value={
                "title": "Call the dentist",
                "due_date": "2026-11-30",
                "due_time": "15:00",
                "duration_minutes": 15,
                "alert_minutes_before": 0,
                "notes": "Confirm cleaning appointment",
                "tags": ["health"],
            },
        ):
            rem = parse_reminder_text("tomorrow at 3pm call the dentist", now_override=fake_now)

        self.assertEqual(rem["title"], "Call the dentist")
        self.assertEqual(rem["due_date"], "2026-11-30")
        self.assertEqual(rem["due_time"], "15:00")
        self.assertTrue(rem["start_iso"].startswith("2026-11-30T15:00:00"))
        self.assertIn("reminder", rem["tags"])

        # Unconfigured webhook gracefully returns configured=False
        orig_url = settings.google_reminder_webhook_url
        orig_secret = settings.google_reminder_secret
        try:
            settings.google_reminder_webhook_url = ""
            res_unconf = dispatch_google_reminder(rem)
            self.assertFalse(res_unconf["configured"])
            self.assertFalse(res_unconf["ok"])

            # Configured webhook success
            class FakePostResp:
                def raise_for_status(self):
                    return None

                def json(self):
                    return {"ok": True, "calendar_created": True, "task_created": True}

            settings.google_reminder_webhook_url = "https://script.google.com/macros/s/fake/exec"
            settings.google_reminder_secret = "sec123"
            with patch("core.reminders.requests.post", return_value=FakePostResp()) as mock_post:
                res_ok = dispatch_google_reminder(rem)
            self.assertTrue(res_ok["ok"])
            self.assertTrue(res_ok["calendar_created"])
            self.assertTrue(res_ok["task_created"])
            sent_payload = mock_post.call_args.kwargs["json"]
            self.assertEqual(sent_payload["secret"], "sec123")
            self.assertEqual(sent_payload["due_date"], "2026-11-30")

            reply = format_reminder_reply(rem, res_ok)
            self.assertTrue(is_bot_reply_text(reply))
            self.assertIn("Google Calendar alarm set", reply)
            self.assertIn("Google Task added", reply)
        finally:
            settings.google_reminder_webhook_url = orig_url
            settings.google_reminder_secret = orig_secret


if __name__ == "__main__":
    unittest.main()
