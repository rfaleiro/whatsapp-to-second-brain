import mimetypes
import re
import subprocess
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from core.config import settings
from core.filter import ExtractedNote

# Canonical category slug -> clean filename stem inside Areas/
CATEGORY_MAP: dict[str, str] = {
    "ideas": "Ideas",
    "tasks": "Tasks",
    "tech_and_ai": "Tech_and_AI",
    "work_and_business": "Work_and_Business",
    "finance": "Finance",
    "health_and_fitness": "Health_and_Fitness",
    "reading_and_learning": "Reading_and_Learning",
    "bookmarks_and_links": "Bookmarks_and_Links",
    "personal": "Personal",
    "inbox": "Inbox",
}

CATEGORY_ALIASES: dict[str, str] = {
    "bookmarks": "bookmarks_and_links",
    "bookmark": "bookmarks_and_links",
    "links": "bookmarks_and_links",
    "link": "bookmarks_and_links",
    "social": "bookmarks_and_links",
    "reels": "bookmarks_and_links",
    "videos": "bookmarks_and_links",
    "saved_links": "bookmarks_and_links",
    "idea": "ideas",
    "ideias": "ideas",
    "ideia": "ideas",
    "brainstorm": "ideas",
    "task": "tasks",
    "todo": "tasks",
    "todos": "tasks",
    "tarefas": "tasks",
    "tarefa": "tasks",
    "tech": "tech_and_ai",
    "ai": "tech_and_ai",
    "technology": "tech_and_ai",
    "coding": "tech_and_ai",
    "software": "tech_and_ai",
    "data_science": "tech_and_ai",
    "work": "work_and_business",
    "business": "work_and_business",
    "career": "work_and_business",
    "projects": "work_and_business",
    "trabalho": "work_and_business",
    "finances": "finance",
    "money": "finance",
    "investing": "finance",
    "financas": "finance",
    "health": "health_and_fitness",
    "fitness": "health_and_fitness",
    "workout": "health_and_fitness",
    "nutrition": "health_and_fitness",
    "saude": "health_and_fitness",
    "reading": "reading_and_learning",
    "learning": "reading_and_learning",
    "books": "reading_and_learning",
    "articles": "reading_and_learning",
    "study": "reading_and_learning",
    "leitura": "reading_and_learning",
    "life": "personal",
    "pessoal": "personal",
    "journal": "personal",
    "family": "personal",
    "travel": "personal",
}

INDEX_HEADER = (
    "# Second Brain — Master Index\n\n"
    "This file is an auto-updated table of contents for every note captured from WhatsApp. "
    "Use it as a map to locate notes in `Areas/`, `Monthly/`, and `Inbox.md`.\n\n"
    "| Date | Title | File | Type | Tags |\n"
    "| --- | --- | --- | --- | --- |\n"
)


def resolve_category(raw_topic: str) -> tuple[str, str]:
    """Normalize a topic slug to a canonical (slug, AreaFilenameStem) pair."""
    slug = "".join(c for c in (raw_topic or "").strip().lower().replace("-", "_").replace(" ", "_") if c.isalnum() or c == "_")
    slug = CATEGORY_ALIASES.get(slug, slug)
    if slug in CATEGORY_MAP:
        return slug, CATEGORY_MAP[slug]
    return "inbox", "Inbox"


def slugify_book_filename(book_title: str) -> str:
    """Convert a book title like 'Hábitos Atômicos' into a clean Drive-safe stem like 'Habitos_Atomicos'."""
    normalized = unicodedata.normalize("NFKD", (book_title or "").strip())
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    words = re.findall(r"[A-Za-z0-9]+", ascii_only)
    if not words:
        return ""
    return "_".join(w.capitalize() if w.islower() else w for w in words)[:80]


def ensure_vault() -> Path:
    vault = settings.second_brain_dir.expanduser()
    vault.mkdir(parents=True, exist_ok=True)
    (vault / "Areas").mkdir(parents=True, exist_ok=True)
    (vault / "Books").mkdir(parents=True, exist_ok=True)
    (vault / "Monthly").mkdir(parents=True, exist_ok=True)
    (vault / "Media").mkdir(parents=True, exist_ok=True)

    index_file = vault / "00_INDEX.md"
    if not index_file.exists():
        index_file.write_text(INDEX_HEADER, encoding="utf-8")

    inbox_file = vault / "Inbox.md"
    if not inbox_file.exists():
        inbox_file.write_text("# Second Brain — WhatsApp Inbox\n", encoding="utf-8")

    return vault


def save_media_file(media_bytes: bytes, message_id: str, mime_type: str) -> Path:
    """Persist downloaded WhatsApp media inside <vault>/Media/ and return its path."""
    vault = ensure_vault()
    clean_mime = (mime_type or "").split(";", 1)[0].strip().lower()
    ext = mimetypes.guess_extension(clean_mime) or {
        "audio/ogg": ".ogg",
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
    }.get(clean_mime, ".bin")
    if ext == ".jpe":
        ext = ".jpg"

    safe_id = "".join(c for c in message_id if c.isalnum() or c in "-_")[:24] or "media"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    file_path = vault / "Media" / f"{stamp}_{safe_id}{ext}"
    file_path.write_bytes(media_bytes)
    return file_path


def _extract_date_parts(timestamp_str: str) -> tuple[str, str]:
    """Return (YYYY-MM-DD, YYYY-MM) from note.timestamp, falling back to today (UTC)."""
    raw = (timestamp_str or "").strip()
    if len(raw) >= 10 and raw[4] == "-" and raw[7] == "-":
        return raw[:10], raw[:7]
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%d"), now.strftime("%Y-%m")


def _format_entry(
    note: ExtractedNote,
    structured: dict,
    area_name: str,
    media_rel: str | None = None,
    in_subdir: bool = False,
) -> str:
    tags_str = " ".join(f"#{t.lstrip('#')}" for t in structured.get("tags", []))
    book_title = (structured.get("book") or "").strip()
    lines = [
        f"\n## {structured['title']}",
        f"- **Captured:** {note.timestamp}",
        f"- **Category:** `{area_name}`",
    ]
    if book_title:
        lines.append(f"- **Book:** `{book_title}`")
    lines.extend(
        [
            f"- **Type:** `{note.msg_type}`",
            f"- **Tags:** {tags_str}",
            f"- **Message ID:** `{note.message_id}`",
            "",
            structured["summary"],
            "",
        ]
    )

    takeaways = [str(t).strip() for t in (structured.get("takeaways") or []) if str(t).strip()][:5]
    if takeaways:
        lines.append("**Key Takeaways:**")
        for item in takeaways:
            lines.append(f"- {item}")
        lines.append("")

    if media_rel:
        rel = f"../{media_rel}" if in_subdir else media_rel
        if note.msg_type == "image":
            lines.append(f"![Captured image]({rel})")
        else:
            lines.append(f"[Attached {note.msg_type}]({rel})")
        lines.append("")

    if structured.get("transcript"):
        lines.extend(
            [
                "<details><summary>Voice Note Transcript</summary>",
                "",
                structured["transcript"],
                "",
                "</details>",
                "",
            ]
        )
    elif structured.get("extracted_text"):
        lines.extend(
            [
                "<details><summary>Extracted Text (OCR)</summary>",
                "",
                structured["extracted_text"],
                "",
                "</details>",
                "",
            ]
        )

    if note.text:
        lines.extend(
            [
                "<details><summary>Original WhatsApp Message</summary>",
                "",
                note.text,
                "",
                "</details>",
                "",
            ]
        )

    lines.append("---\n")
    return "\n".join(lines)


def _escape_table_cell(value: str) -> str:
    return (value or "").replace("|", "/").replace("\n", " ").strip()


def append_to_markdown(note: ExtractedNote, structured: dict, media_path: Path | None = None) -> Path:
    """Append the summarized note to Inbox.md, Areas/<Category>.md, Monthly/<YYYY-MM>.md, and 00_INDEX.md."""
    vault = ensure_vault()
    media_rel: str | None = None
    if media_path is not None:
        try:
            media_rel = str(media_path.relative_to(vault))
        except ValueError:
            media_rel = str(media_path)

    slug, area_name = resolve_category(structured.get("topic", "inbox"))
    book_title = (structured.get("book") or "").strip()
    book_stem = slugify_book_filename(book_title) if book_title else ""
    if book_stem and slug == "inbox":
        slug, area_name = "reading_and_learning", "Reading_and_Learning"

    structured["topic"] = slug
    structured["area_file"] = f"Areas/{area_name}.md" if slug != "inbox" else "Inbox.md"
    if book_stem:
        structured["book_file"] = f"Books/{book_stem}.md"

    # 1. Chronological Inbox.md
    inbox_file = vault / "Inbox.md"
    with inbox_file.open("a", encoding="utf-8") as f:
        f.write(_format_entry(note, structured, area_name=area_name, media_rel=media_rel, in_subdir=False))

    # 2. Area file (Areas/<Category>.md)
    if slug != "inbox":
        area_file = vault / "Areas" / f"{area_name}.md"
        if not area_file.exists():
            heading = area_name.replace("_", " ")
            area_file.write_text(f"# Second Brain — {heading}\n", encoding="utf-8")
        with area_file.open("a", encoding="utf-8") as f:
            f.write(_format_entry(note, structured, area_name=area_name, media_rel=media_rel, in_subdir=True))

    # 2b. Per-book highlights file (Books/<Book_Title>.md)
    if book_stem:
        book_file = vault / "Books" / f"{book_stem}.md"
        if not book_file.exists():
            book_file.write_text(f"# Book Notes — {book_title}\n", encoding="utf-8")
        with book_file.open("a", encoding="utf-8") as f:
            f.write(_format_entry(note, structured, area_name=area_name, media_rel=media_rel, in_subdir=True))

    # 3. Monthly rollup (Monthly/YYYY-MM.md)
    date_str, month_str = _extract_date_parts(note.timestamp)
    monthly_file = vault / "Monthly" / f"{month_str}.md"
    if not monthly_file.exists():
        monthly_file.write_text(f"# Second Brain — {month_str}\n", encoding="utf-8")
    with monthly_file.open("a", encoding="utf-8") as f:
        f.write(_format_entry(note, structured, area_name=area_name, media_rel=media_rel, in_subdir=True))

    # 4. Master index row (00_INDEX.md) for fast Gemini retrieval
    index_file = vault / "00_INDEX.md"
    tags_str = " ".join(f"#{t.lstrip('#')}" for t in structured.get("tags", []))
    primary_file = structured.get("book_file") or structured["area_file"]
    row = (
        f"| {date_str} "
        f"| {_escape_table_cell(structured['title'])} "
        f"| `{primary_file}` "
        f"| `{note.msg_type}` "
        f"| {_escape_table_cell(tags_str)} |\n"
    )
    with index_file.open("a", encoding="utf-8") as f:
        f.write(row)

    if settings.auto_git_commit:
        git_sync(vault, structured["title"])

    return inbox_file


def git_sync(vault_path: Path, note_title: str) -> tuple[bool, str]:
    try:
        subprocess.run(["git", "add", "."], cwd=vault_path, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", f"Add note: {note_title}"],
            cwd=vault_path,
            check=True,
            capture_output=True,
        )
        return True, "Committed changes to Git."
    except subprocess.CalledProcessError as e:
        return False, e.stderr.decode("utf-8", errors="ignore") or "Nothing to commit."
