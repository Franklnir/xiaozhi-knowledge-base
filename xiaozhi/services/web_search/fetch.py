"""Bounded streaming HTML fetcher and clean article text extractor."""

import time

import requests
from bs4 import BeautifulSoup

from xiaozhi.services.scraper_service import (
    extract_structured_text_bs4,
    validate_scrape_url,
)

DEFAULT_MAX_HTML_BYTES = 400_000  # ~400 KB limit to prevent RAM spikes on huge HTML pages
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
}
_NOISE_SELECTOR = "script, style, nav, aside, footer, header, form, .related, .advertisement, .ads"


def fetch_bounded_html(
    url: str,
    *,
    max_bytes: int = DEFAULT_MAX_HTML_BYTES,
    connect_timeout: float = 2.0,
    read_timeout: float = 2.5,
    total_deadline_seconds: float = 3.0,
) -> str | None:
    """Fetch HTML safely with SSRF validation, byte cap, and strict wall-clock deadline."""
    if not url or not url.startswith("http"):
        return None
    val = validate_scrape_url(url)
    if not val.get("valid"):
        return None
    safe_url = val.get("url", url)
    deadline = time.monotonic() + max(0.5, float(total_deadline_seconds))

    try:
        with requests.get(
            safe_url,
            headers=DEFAULT_HEADERS,
            timeout=(connect_timeout, read_timeout),
            stream=True,
        ) as resp:
            if resp.status_code != 200:
                return None
            content_type = resp.headers.get("content-type", "").lower()
            if "text/html" not in content_type and "application/xhtml" not in content_type:
                return None

            buf = bytearray()
            for chunk in resp.iter_content(chunk_size=16384):
                if not chunk:
                    continue
                remaining = max_bytes - len(buf)
                if remaining <= 0:
                    break
                buf.extend(chunk[:remaining])
                if time.monotonic() >= deadline or len(buf) >= max_bytes:
                    break

            if not buf:
                return None
            encoding = resp.encoding or "utf-8"
            try:
                return buf.decode(encoding, errors="replace")
            except LookupError:
                return buf.decode("utf-8", errors="replace")
    except Exception:
        return None


def extract_clean_article_text(html: str, max_chars: int = 25_000) -> str:
    """Prefer semantic article body containers before falling back to structured page extraction."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    container = soup.select_one("article, .detail-text, .post-content, [itemprop='articleBody'], main")
    if container is not None:
        for node in container.select(_NOISE_SELECTOR):
            node.decompose()
        paragraphs = [p.get_text(" ", strip=True) for p in container.find_all(["h1", "h2", "h3", "p", "li"])]
        text = "\n\n".join(p for p in paragraphs if len(p) >= 25)
        if len(text.split()) >= 30:
            return text[:max_chars]
    return extract_structured_text_bs4(soup, max_chars=max_chars)
