from __future__ import annotations

import ipaddress
import re
from urllib.parse import quote_plus, urlparse

import requests
from bs4 import BeautifulSoup

URL_PATTERN = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def extract_urls(text: str) -> list[str]:
    """Return deduplicated HTTP(S) URLs found in text."""
    if not text:
        return []
    found: list[str] = []
    for raw in URL_PATTERN.findall(text):
        cleaned = raw.rstrip(".,;:!?)")
        if cleaned and cleaned not in found:
            found.append(cleaned)
    return found


def _is_safe_public_url(url: str) -> bool:
    """Avoid fetching localhost/private-network URLs."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False
        host = parsed.hostname.lower()
        if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
            return False
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                return False
        except ValueError:
            pass
        return True
    except Exception:
        return False


def _fetch_youtube_oembed(url: str, timeout: int = 8) -> dict[str, str]:
    oembed_url = f"https://www.youtube.com/oembed?url={quote_plus(url)}&format=json"
    resp = requests.get(oembed_url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    if resp.status_code != 200:
        return {}
    data = resp.json()
    result: dict[str, str] = {}
    if data.get("title"):
        result["title"] = str(data["title"]).strip()
    if data.get("author_name"):
        result["author"] = str(data["author_name"]).strip()
    return result


def fetch_url_context(url: str, timeout: int = 8, max_body_chars: int = 2000) -> dict[str, str]:
    """Fetch public title, OpenGraph description, and readable excerpt for a URL.

    Gracefully returns whatever public metadata is available; never bypasses
    logins, paywalls, or anti-bot challenges.
    """
    if not _is_safe_public_url(url):
        return {}

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    info: dict[str, str] = {"url": url, "domain": host}

    # 1. YouTube / Shorts oEmbed (fast & reliable title + channel)
    if host in YOUTUBE_HOSTS:
        try:
            info.update(_fetch_youtube_oembed(url, timeout=timeout))
        except Exception:
            pass

    # 2. Fetch public HTML for OpenGraph tags and readable body text
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9,pt-BR;q=0.8"},
            timeout=timeout,
            allow_redirects=True,
        )
        content_type = (resp.headers.get("Content-Type") or "").lower()
        if resp.status_code != 200 or "text/html" not in content_type:
            return info if len(info) > 2 else {}

        soup = BeautifulSoup(resp.text[:200_000], "html.parser")

        def _meta(*attrs_list: dict[str, str]) -> str:
            for attrs in attrs_list:
                tag = soup.find("meta", attrs=attrs)
                if tag and tag.get("content"):
                    val = str(tag["content"]).strip()
                    if val:
                        return val
            return ""

        og_title = _meta({"property": "og:title"}, {"name": "twitter:title"})
        og_desc = _meta(
            {"property": "og:description"},
            {"name": "description"},
            {"name": "twitter:description"},
        )
        html_title = soup.title.string.strip() if soup.title and soup.title.string else ""

        if "title" not in info and (og_title or html_title):
            candidate = og_title or html_title
            # Skip generic login-wall titles
            if candidate.lower() not in {"instagram", "login • instagram", "x", "log in"}:
                info["title"] = candidate

        if og_desc:
            info["description"] = og_desc

        # Extract readable article paragraphs for regular web pages (skip YouTube/Instagram JS shells)
        if host not in YOUTUBE_HOSTS and "instagram.com" not in host:
            for bad in soup(["script", "style", "noscript", "header", "footer", "nav"]):
                bad.decompose()
            container = soup.find("article") or soup.find("main") or soup.body
            if container:
                text = " ".join(container.get_text(" ", strip=True).split())
                if len(text) > 80:
                    info["excerpt"] = text[:max_body_chars]
    except Exception:
        pass

    # Return only if we actually learned something beyond url + domain
    return info if any(k in info for k in ("title", "author", "description", "excerpt")) else {}


def build_link_context_block(
    raw_text: str,
    wa_preview_title: str = "",
    wa_preview_desc: str = "",
    max_urls: int = 2,
) -> str:
    """Build a compact text block with fetched URL metadata + WhatsApp link previews."""
    sections: list[str] = []

    if wa_preview_title or wa_preview_desc:
        lines = ["WhatsApp Embedded Link Preview:"]
        if wa_preview_title:
            lines.append(f"- Title: {wa_preview_title.strip()}")
        if wa_preview_desc:
            lines.append(f"- Description: {wa_preview_desc.strip()}")
        sections.append("\n".join(lines))

    for url in extract_urls(raw_text)[:max_urls]:
        ctx = fetch_url_context(url)
        if not ctx:
            continue
        lines = [f"Fetched Content for {url}:"]
        if ctx.get("title"):
            lines.append(f"- Title: {ctx['title']}")
        if ctx.get("author"):
            lines.append(f"- Author/Channel: {ctx['author']}")
        if ctx.get("description"):
            lines.append(f"- Description: {ctx['description']}")
        if ctx.get("excerpt"):
            lines.append(f"- Page Excerpt: {ctx['excerpt']}")
        sections.append("\n".join(lines))

    return "\n\n".join(sections)
