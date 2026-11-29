import base64
import json
import time
import requests
from core.config import settings
from core.links import build_link_context_block, extract_urls

ALLOWED_TOPICS = (
    '"ideas", "tasks", "tech_and_ai", "work_and_business", '
    '"finance", "health_and_fitness", "reading_and_learning", '
    '"bookmarks_and_links", "personal", "inbox"'
)

SYSTEM_PROMPT = f"""You are a Second Brain knowledge-capture agent.
Given a raw quick note sent via WhatsApp (plus any fetched link context or preview), extract:
1. "title": A concise 3-7 word title.
2. "summary": A clean, well-structured Markdown summary preserving all facts, links, and action items. If link context was provided, summarize what the linked page/video/post is actually about.
3. "topic": Choose EXACTLY ONE category slug from: {ALLOWED_TOPICS}.
   - If the note is a quote, highlight, or note from a book, choose "reading_and_learning".
   - If the note is a link and its fetched content clearly fits a specific area (like "tech_and_ai", "health_and_fitness", "finance", "reading_and_learning", "work_and_business", "ideas"), choose that specific area.
   - Use "bookmarks_and_links" for saved links, social posts, reels, or videos that are general entertainment or whose content could not be fetched.
   - Use "inbox" only if none clearly fit.
4. "tags": A list of 1-4 lowercase tags without '#'.
5. "book": If this note is a quote, highlight, or note from a specific book, return the clean book title (e.g., "Atomic Habits"). Otherwise return "".
6. "takeaways": A list of up to 5 concise, high-signal main takeaways (1 crisp sentence each; use fewer if the note is very short—never pad with filler).

Write the title, summary, and takeaways in the same language as the user's note (or the fetched content if the note is just a bare link).
Respond strictly as valid JSON with keys: title, summary, topic, tags, book, takeaways."""

VOICE_SYSTEM_PROMPT = f"""You are a Second Brain knowledge-capture agent.
Given a WhatsApp voice note audio recording, transcribe it accurately and structure it:
1. "title": A concise 3-7 word title.
2. "summary": A clean, well-structured Markdown summary preserving all facts, ideas, and action items.
3. "transcript": A faithful, punctuated transcript of what was spoken.
4. "topic": Choose EXACTLY ONE category slug from: {ALLOWED_TOPICS}. Use "reading_and_learning" for book notes, or "inbox" only if none clearly fit.
5. "tags": A list of 1-4 lowercase tags without '#'.
6. "book": If the voice note mentions notes/thoughts from a specific book, return the clean book title; otherwise "".
7. "takeaways": A list of up to 5 concise, high-signal main takeaways (1 crisp sentence each; use fewer if short—never pad with filler).

Write the title, summary, transcript, and takeaways in the same language spoken in the voice note.
Respond strictly as valid JSON with keys: title, summary, transcript, topic, tags, book, takeaways."""

IMAGE_SYSTEM_PROMPT = f"""You are a Second Brain knowledge-capture agent.
Given an image or screenshot sent via WhatsApp (and an optional caption or active book title), analyze its contents, extract any visible text (OCR), and structure it:
1. "title": A concise 3-7 word title.
2. "summary": A clean, well-structured Markdown summary capturing the key information, visible text, diagrams, links, or action items. If it is a book page/highlight, summarize the core idea and mention the book title.
3. "extracted_text": Faithful transcription (OCR) of the key/highlighted text visible in the image (or empty string if none).
4. "topic": Choose EXACTLY ONE category slug from: {ALLOWED_TOPICS}.
   - If the image is a book page, Kindle/e-reader screenshot, or reading highlight (or a book title is provided in the caption), ALWAYS choose "reading_and_learning".
   - Use "inbox" only if none clearly fit.
5. "tags": A list of 1-4 lowercase tags without '#' (include "book" if it is from a book).
6. "book": The clean book title if this is a book screenshot/highlight (prioritize the book name given in the user caption or active book hint, or extract it from visible headers/titles in the image). Return "" if not from a book.
7. "takeaways": A list of up to 5 concise, high-signal main takeaways from the image/text (1 crisp sentence each; use fewer if brief—never pad with filler).

Match the language of the caption or the text in the image (default to English if purely visual with no text).
Respond strictly as valid JSON with keys: title, summary, extracted_text, topic, tags, book, takeaways."""

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def _is_gemini_endpoint() -> bool:
    return "generativelanguage.googleapis.com" in settings.llm_base_url


def _candidate_models() -> list[str]:
    models = [settings.llm_model]
    fallback = settings.llm_fallback_model.strip()
    if fallback and fallback not in models:
        models.append(fallback)
    elif _is_gemini_endpoint():
        for default_fb in ("gemini-3.6-flash", "gemini-3.5-flash-lite"):
            if default_fb not in models:
                models.append(default_fb)
    return models


def _clean_mime(mime_type: str, default: str) -> str:
    clean = (mime_type or "").split(";", 1)[0].strip().lower()
    return clean or default


def _parse_json_response(content: str) -> dict:
    text = (content or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return json.loads(text)


def _call_openai_chat(messages: list[dict]) -> dict:
    url = f"{settings.llm_base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
    }

    last_exc: Exception | None = None
    for model in _candidate_models():
        payload = {
            "model": model,
            "messages": messages,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }
        for attempt in range(2):
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=45)
                if resp.status_code in RETRYABLE_STATUS_CODES:
                    last_exc = requests.HTTPError(
                        f"{resp.status_code} Server Error for model '{model}': {resp.text[:200]}",
                        response=resp,
                    )
                    if attempt == 0:
                        time.sleep(1.0)
                        continue
                    break
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"]
                return _parse_json_response(content)
            except Exception as exc:
                last_exc = exc
                break

    raise last_exc or RuntimeError("Unknown LLM error")


def _call_gemini_native_multimodal(
    system_prompt: str,
    user_text: str,
    media_bytes: bytes,
    mime_type: str,
) -> dict:
    """Call Gemini native generateContent REST API for inline audio (e.g. WhatsApp audio/ogg)."""
    b64 = base64.b64encode(media_bytes).decode("ascii")
    headers = {
        "x-goog-api-key": settings.llm_api_key,
        "Content-Type": "application/json",
    }

    last_exc: Exception | None = None
    for model in _candidate_models():
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": user_text},
                        {"inline_data": {"mime_type": mime_type, "data": b64}},
                    ],
                }
            ],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
            },
        }
        for attempt in range(2):
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=60)
                if resp.status_code in RETRYABLE_STATUS_CODES:
                    last_exc = requests.HTTPError(
                        f"{resp.status_code} Server Error for model '{model}': {resp.text[:200]}",
                        response=resp,
                    )
                    if attempt == 0:
                        time.sleep(1.0)
                        continue
                    break
                resp.raise_for_status()
                data = resp.json()
                parts = data["candidates"][0]["content"]["parts"]
                content = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
                return _parse_json_response(content)
            except Exception as exc:
                last_exc = exc
                break

    raise last_exc or RuntimeError("Unknown Gemini multimodal error")


def _clean_takeaways(raw_takeaways: object) -> list[str]:
    if not isinstance(raw_takeaways, list):
        return []
    cleaned = [str(item).strip().lstrip("-•* ").strip() for item in raw_takeaways if str(item).strip()]
    return cleaned[:5]


def summarize_note(
    raw_text: str,
    wa_preview_title: str = "",
    wa_preview_desc: str = "",
    fetch_links: bool = True,
) -> dict:
    """Call OpenAI-compatible LLM endpoint with retry + fallback on transient 5xx/429 errors."""
    user_content = raw_text
    if fetch_links and (wa_preview_title or wa_preview_desc or extract_urls(raw_text)):
        link_ctx = build_link_context_block(
            raw_text,
            wa_preview_title=wa_preview_title,
            wa_preview_desc=wa_preview_desc,
        )
        if link_ctx:
            user_content = f"Original Note:\n{raw_text}\n\n---\n{link_ctx}"

    try:
        parsed = _call_openai_chat(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ]
        )
        return {
            "title": parsed.get("title", "Quick Note"),
            "summary": parsed.get("summary", raw_text),
            "topic": parsed.get("topic", "inbox").strip().lower() or "inbox",
            "tags": parsed.get("tags", ["whatsapp"]),
            "book": (parsed.get("book") or "").strip(),
            "takeaways": _clean_takeaways(parsed.get("takeaways")),
        }
    except Exception as exc:
        return {
            "title": "Unprocessed WhatsApp Note",
            "summary": raw_text,
            "topic": "inbox",
            "tags": ["whatsapp", "unprocessed"],
            "book": "",
            "takeaways": [],
            "error": str(exc),
        }


def summarize_audio_note(audio_bytes: bytes, mime_type: str = "audio/ogg", active_book: str = "") -> dict:
    """Transcribe and summarize a WhatsApp voice note using Gemini (or OpenAI-compatible audio)."""
    clean_mime = _clean_mime(mime_type, "audio/ogg")
    prompt_text = "Transcribe and summarize this WhatsApp voice note."
    if active_book.strip():
        prompt_text += f"\n\nActive reading session book (use if this voice note is about the book): {active_book.strip()}"

    try:
        if _is_gemini_endpoint():
            parsed = _call_gemini_native_multimodal(
                system_prompt=VOICE_SYSTEM_PROMPT,
                user_text=prompt_text,
                media_bytes=audio_bytes,
                mime_type=clean_mime,
            )
        else:
            fmt = clean_mime.split("/", 1)[-1]
            b64 = base64.b64encode(audio_bytes).decode("ascii")
            parsed = _call_openai_chat(
                [
                    {"role": "system", "content": VOICE_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt_text},
                            {"type": "input_audio", "input_audio": {"data": b64, "format": fmt}},
                        ],
                    },
                ]
            )
        tags = list(parsed.get("tags", ["whatsapp", "voice"]))
        if "voice" not in tags:
            tags.append("voice")
        book = (parsed.get("book") or "").strip()
        if book and "book" not in tags:
            tags.append("book")
        return {
            "title": parsed.get("title", "WhatsApp Voice Note"),
            "summary": parsed.get("summary", parsed.get("transcript", "(Voice note)")),
            "transcript": parsed.get("transcript", ""),
            "topic": parsed.get("topic", "inbox").strip().lower() or "inbox",
            "tags": tags,
            "book": book,
            "takeaways": _clean_takeaways(parsed.get("takeaways")),
        }
    except Exception as exc:
        return {
            "title": "Unprocessed WhatsApp Voice Note",
            "summary": "Could not transcribe voice note automatically.",
            "transcript": "",
            "topic": "inbox",
            "tags": ["whatsapp", "voice", "unprocessed"],
            "book": "",
            "takeaways": [],
            "error": str(exc),
        }


def summarize_image_note(
    image_bytes: bytes,
    mime_type: str = "image/jpeg",
    caption: str = "",
    active_book: str = "",
) -> dict:
    """Analyze, OCR, and summarize an image/screenshot sent via WhatsApp."""
    clean_mime = _clean_mime(mime_type, "image/jpeg")
    b64 = base64.b64encode(image_bytes).decode("ascii")
    prompt_text = "Analyze and summarize this image for my Second Brain."
    if caption.strip():
        prompt_text += f"\n\nUser caption (may contain the book title or context): {caption.strip()}"
    elif active_book.strip():
        prompt_text += f"\n\nActive reading session book (use if this image is a book page/highlight): {active_book.strip()}"

    try:
        parsed = _call_openai_chat(
            [
                {"role": "system", "content": IMAGE_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt_text},
                        {"type": "image_url", "image_url": {"url": f"data:{clean_mime};base64,{b64}"}},
                    ],
                },
            ]
        )
        tags = list(parsed.get("tags", ["whatsapp", "image"]))
        if "image" not in tags:
            tags.append("image")
        book = (parsed.get("book") or "").strip()
        topic = parsed.get("topic", "inbox").strip().lower() or "inbox"
        if book:
            topic = "reading_and_learning"
            if "book" not in tags:
                tags.append("book")
        return {
            "title": parsed.get("title", "WhatsApp Image Note"),
            "summary": parsed.get("summary", caption or "(Image note)"),
            "extracted_text": parsed.get("extracted_text", ""),
            "topic": topic,
            "tags": tags,
            "book": book,
            "takeaways": _clean_takeaways(parsed.get("takeaways")),
        }
    except Exception as exc:
        return {
            "title": "Unprocessed WhatsApp Image",
            "summary": caption or "Image captured (automatic analysis unavailable).",
            "extracted_text": "",
            "topic": "inbox",
            "tags": ["whatsapp", "image", "unprocessed"],
            "book": active_book.strip(),
            "takeaways": [],
            "error": str(exc),
        }
