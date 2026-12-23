"""Bounded streaming HTML fetcher and clean article text extractor."""

import json
import time
from typing import Any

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


def _iter_jsonld_objects(data: Any):
    if isinstance(data, dict):
        yield data
        graph = data.get("@graph")
        if isinstance(graph, list):
            for node in graph:
                yield from _iter_jsonld_objects(node)
    elif isinstance(data, list):
        for item in data:
            yield from _iter_jsonld_objects(item)


def extract_metadata_fallback(html: str, max_chars: int = 2500) -> dict[str, str]:
    """Extract articleBody or description from JSON-LD and meta tags when HTML body is sparse/SPA."""
    if not html:
        return {}
    soup = BeautifulSoup(html, "html.parser")
    meta_title = ""
    og_title = soup.find("meta", property="og:title")
    if og_title and og_title.get("content"):
        meta_title = str(og_title["content"]).strip()
    elif soup.title and soup.title.string:
        meta_title = soup.title.string.strip()

    # 1. Prefer JSON-LD articleBody (common on modern Indonesian news portals)
    best_body = ""
    best_desc = ""
    for script in soup.find_all("script", type="application/ld+json"):
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            continue
        for obj in _iter_jsonld_objects(parsed):
            body = str(obj.get("articleBody") or "").strip()
            if len(body) > len(best_body):
                best_body = body
            desc = str(obj.get("description") or "").strip()
            if len(desc) > len(best_desc):
                best_desc = desc
            if not meta_title and obj.get("headline"):
                meta_title = str(obj.get("headline")).strip()

    if len(best_body.split()) >= 15:
        return {
            "title": meta_title[:160],
            "content": best_body[:max_chars],
            "source_type": "jsonld_article",
            "content_type": "Artikel JSON-LD",
        }

    # 2. Fallback to OpenGraph / meta description
    candidates = [best_desc]
    for attrs in (
        {"property": "og:description"},
        {"name": "description"},
        {"name": "twitter:description"},
    ):
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content"):
            candidates.append(str(tag["content"]).strip())
    longest_desc = max((c for c in candidates if c), key=len, default="")
    if len(longest_desc) >= 40:
        return {
            "title": meta_title[:160],
            "content": longest_desc[:max_chars],
            "source_type": "meta_excerpt",
            "content_type": "Ringkasan Metadata Halaman",
        }
    return {}


def classify_scrape_error(exc: Exception) -> str:
    """Turn low-level HTTP/network exceptions into clear Indonesian diagnostic messages."""
    if isinstance(exc, requests.exceptions.Timeout):
        return "Batas waktu habis (Timeout): Website tujuan terlalu lambat merespons."
    if isinstance(exc, requests.exceptions.SSLError):
        return "Koneksi aman gagal (SSL error): Sertifikat website tujuan bermasalah."
    if isinstance(exc, requests.exceptions.ConnectionError):
        detail = str(exc).lower()
        if "nameresolutionerror" in detail or "getaddrinfo failed" in detail or "name or service not known" in detail:
            return "Domain tidak ditemukan (DNS gagal): Periksa kembali alamat website."
        return "Gagal terhubung ke website. Periksa apakah URL aktif dan dapat diakses."
    if isinstance(exc, requests.exceptions.HTTPError):
        resp = getattr(exc, "response", None)
        code = getattr(resp, "status_code", None)
        if code == 429:
            return "Website membatasi permintaan sementara (HTTP 429 Rate Limit)."
        if code in (401, 403):
            return f"Akses ditolak oleh website tujuan (HTTP {code})."
        if code == 404:
            return "Halaman tidak ditemukan (HTTP 404)."
        if isinstance(code, int) and code >= 500:
            return f"Server website tujuan sedang bermasalah (HTTP {code})."
        if code is not None:
            return f"Website mengembalikan status HTTP {code}."
        reason = str(exc).strip()[:100]
        return f"Respon HTTP tidak valid dari website tujuan ({reason or 'tanpa status'})."
    return f"Gagal mengekstrak web: {str(exc)[:120]}"
