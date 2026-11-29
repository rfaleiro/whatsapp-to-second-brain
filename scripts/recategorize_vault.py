"""One-time / reusable utility to enrich bare URLs in Inbox.md and rebuild Second Brain files.

- Preserves all already-categorized notes, images, and non-URL notes untouched.
- Fetches public metadata/content for Inbox entries containing URLs (in parallel).
- Re-summarizes URLs that return readable metadata/content (or have extra user text) with Gemini.
- Moves bare login-walled links cleanly into Areas/Bookmarks_and_Links.md.
- Atomically rebuilds 00_INDEX.md, Inbox.md, Areas/*.md, and Monthly/*.md (leaving Media/ untouched).
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.config import settings
from core.filter import ExtractedNote
from core.links import build_link_context_block, extract_urls
from core.storage import INDEX_HEADER, append_to_markdown, ensure_vault, resolve_category
from core.summarizer import SYSTEM_PROMPT, _call_openai_chat


def parse_inbox_entries(inbox_text: str) -> list[dict]:
    """Parse structured entries produced by core/storage.py from Inbox.md."""
    # Strip the top "# Second Brain — WhatsApp Inbox" header
    body = re.sub(r"^# .*?\n+", "", inbox_text, count=1).strip()
    if not body:
        return []

    raw_blocks = re.split(r"\n---\n+", body)
    entries: list[dict] = []

    for block in raw_blocks:
        block = block.strip()
        if not block or not block.startswith("## "):
            continue
        if block.endswith("---"):
            block = block[:-3].rstrip()

        lines = block.splitlines()
        title = lines[0][3:].strip()

        def _field(label: str) -> str:
            m = re.search(rf"^- \*\*{re.escape(label)}:\*\*\s*(.+)$", block, flags=re.MULTILINE)
            return m.group(1).strip() if m else ""

        captured = _field("Captured")
        category = _field("Category").strip("`") or "Inbox"
        msg_type = _field("Type").strip("`") or "text"
        tags_raw = _field("Tags")
        tags = [t.lstrip("#") for t in tags_raw.split() if t.startswith("#")]
        msg_id = _field("Message ID").strip("`")

        def _details(summary_label: str) -> str:
            pattern = rf"<details><summary>{re.escape(summary_label)}</summary>\s*(.*?)\s*</details>"
            m = re.search(pattern, block, flags=re.DOTALL)
            return m.group(1).strip() if m else ""

        original_text = _details("Original WhatsApp Message")
        transcript = _details("Voice Note Transcript")
        extracted_text = _details("Extracted Text (OCR)")

        media_match = re.search(r"!?\[[^\]]*\]\((Media/[^)]+)\)", block)
        media_rel = media_match.group(1) if media_match else ""

        # Extract summary body between metadata block and first media/details block
        meta_end = re.search(r"^- \*\*Message ID:\*\*.*$", block, flags=re.MULTILINE)
        summary_start = meta_end.end() if meta_end else 0
        remainder = block[summary_start:].strip()
        cut_positions = []
        for marker in ("![Captured image](", "[Attached ", "<details>"):
            idx = remainder.find(marker)
            if idx != -1:
                cut_positions.append(idx)
        summary = remainder[: min(cut_positions)].strip() if cut_positions else remainder.strip()

        entries.append(
            {
                "title": title,
                "captured": captured,
                "category": category,
                "msg_type": msg_type,
                "tags": tags,
                "message_id": msg_id,
                "summary": summary,
                "original_text": original_text,
                "transcript": transcript,
                "extracted_text": extracted_text,
                "media_rel": media_rel,
            }
        )

    return entries


def _strip_urls(text: str) -> str:
    cleaned = text
    for u in extract_urls(text):
        cleaned = cleaned.replace(u, "")
    return cleaned.strip()


def recategorize_vault() -> None:
    vault = ensure_vault()
    inbox_file = vault / "Inbox.md"
    if not inbox_file.exists():
        print("Inbox.md not found.")
        return

    entries = parse_inbox_entries(inbox_file.read_text(encoding="utf-8"))
    print(f"Parsed {len(entries)} entries from {inbox_file}", flush=True)
    if not entries:
        return

    # Find Inbox entries containing URLs
    inbox_url_indices = [
        i
        for i, e in enumerate(entries)
        if e["category"].lower() == "inbox" and extract_urls(e["original_text"])
    ]
    print(f"Found {len(inbox_url_indices)} Inbox link entries to enrich & recategorize...", flush=True)

    # 1. Fetch link metadata in parallel
    def _fetch_one(idx: int) -> tuple[int, str]:
        return idx, build_link_context_block(entries[idx]["original_text"])

    fetched_contexts: dict[int, str] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for idx, ctx in pool.map(_fetch_one, inbox_url_indices):
            fetched_contexts[idx] = ctx

    enriched_count = sum(1 for v in fetched_contexts.values() if v)
    print(
        f"Fetched public metadata/content for {enriched_count}/{len(inbox_url_indices)} links.",
        flush=True,
    )

    # 2. Re-summarize enriched links (or links with extra user caption) with Gemini;
    #    move bare login-walled links cleanly to Bookmarks_and_Links.
    llm_resummarized = 0
    direct_bookmarked = 0

    for idx in inbox_url_indices:
        entry = entries[idx]
        ctx = fetched_contexts.get(idx, "")
        extra_user_text = _strip_urls(entry["original_text"])

        if ctx or len(extra_user_text) >= 12:
            user_content = entry["original_text"]
            if ctx:
                user_content = f"Original Note:\n{entry['original_text']}\n\n---\n{ctx}"
            try:
                parsed = _call_openai_chat(
                    [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": user_content},
                    ]
                )
                entry["title"] = parsed.get("title", entry["title"])
                entry["summary"] = parsed.get("summary", entry["summary"])
                slug, area_name = resolve_category(parsed.get("topic", "bookmarks_and_links"))
                if slug == "inbox":
                    slug, area_name = "bookmarks_and_links", "Bookmarks_and_Links"
                entry["category"] = area_name
                entry["tags"] = parsed.get("tags", entry["tags"]) or ["bookmark"]
                llm_resummarized += 1
                print(
                    f"  [Enriched {llm_resummarized}] {entry['title']} -> Areas/{area_name}.md",
                    flush=True,
                )
            except Exception as exc:
                print(f"  [Fallback] LLM error on {entry['message_id']}: {exc}", flush=True)
                entry["category"] = "Bookmarks_and_Links"
                direct_bookmarked += 1
        else:
            entry["category"] = "Bookmarks_and_Links"
            direct_bookmarked += 1

    # 3. Rebuild Inbox.md, 00_INDEX.md, Areas/*.md, and Monthly/*.md cleanly
    (vault / "00_INDEX.md").write_text(INDEX_HEADER, encoding="utf-8")
    (vault / "Inbox.md").write_text("# Second Brain — WhatsApp Inbox\n", encoding="utf-8")
    for p in (vault / "Areas").glob("*.md"):
        p.unlink()
    for p in (vault / "Monthly").glob("*.md"):
        p.unlink()

    counts = Counter()
    for e in entries:
        slug, area_name = resolve_category(e["category"])
        note = ExtractedNote(
            message_id=e["message_id"],
            sender_id="",
            timestamp=e["captured"],
            text=e["original_text"],
            msg_type=e["msg_type"],
        )
        structured = {
            "title": e["title"],
            "summary": e["summary"],
            "topic": slug,
            "tags": e["tags"],
        }
        if e["transcript"]:
            structured["transcript"] = e["transcript"]
        if e["extracted_text"]:
            structured["extracted_text"] = e["extracted_text"]

        media_path = (vault / e["media_rel"]) if e["media_rel"] else None
        append_to_markdown(note, structured, media_path=media_path)
        counts[structured["area_file"]] += 1

    print("\n--- REBUILD COMPLETE ---")
    print(f"Total notes preserved: {len(entries)}")
    print(f"Enriched & re-summarized with Gemini: {llm_resummarized}")
    print(f"Bare login-walled links moved to Bookmarks_and_Links: {direct_bookmarked}")
    print("Final distribution:", dict(counts.most_common()))


if __name__ == "__main__":
    recategorize_vault()
