"""On-demand resolver for Google News wrapper URLs to publisher article URLs."""

import re
from difflib import SequenceMatcher
from urllib.parse import urlsplit

from xiaozhi.services.scraper_service import validate_scrape_url

_STOP_WORDS = {
    "yang", "dan", "di", "ke", "dari", "untuk", "dengan", "pada", "ini", "itu",
    "com", "co", "id", "www", "http", "https", "news", "berita",
}


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", (text or "").casefold()) if len(w) >= 3 and w not in _STOP_WORDS}


def _clean_news_title(title: str, publisher: str) -> str:
    cleaned = (title or "").strip()
    if publisher:
        pattern = r"\s+[-|]\s+" + re.escape(publisher.strip()) + r"$"
        cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s+-\s+[A-Za-z0-9._-]+\.(?:com|co\.id|id|org|net)$", "", cleaned, flags=re.IGNORECASE).strip()
    return cleaned


def _title_match_score(wanted_title: str, candidate_title: str) -> float:
    w_norm = " ".join(re.findall(r"\w+", wanted_title.casefold()))
    c_norm = " ".join(re.findall(r"\w+", candidate_title.casefold()))
    if not w_norm or not c_norm:
        return 0.0
    seq_ratio = SequenceMatcher(None, w_norm, c_norm, autojunk=False).ratio()
    w_toks = _tokens(wanted_title)
    c_toks = _tokens(candidate_title)
    if not w_toks or not c_toks:
        return seq_ratio
    overlap = len(w_toks & c_toks)
    token_ratio = overlap / len(w_toks)
    if overlap >= 2 and token_ratio >= 0.55:
        return max(seq_ratio, token_ratio)
    return seq_ratio


def resolve_news_article_url(title: str, publisher: str = "", *, timeout: float = 3.0) -> str:
    """Resolve a news headline+publisher to a direct HTTPS article URL on demand."""
    pub = (publisher or "").strip()
    if pub.casefold() == "kompas.com":
        from xiaozhi.services.news_service import resolve_kompas_article_url

        return resolve_kompas_article_url(title)

    clean_title = _clean_news_title(title, pub)
    if len(re.findall(r"\w+", clean_title)) < 3:
        return ""

    query = f'"{clean_title[:140]}" {pub}'.strip()
    from xiaozhi.mcp import tool_helpers

    try:
        items = tool_helpers._search_duckduckgo(query, max_results=4, timeout=timeout) or []
    except Exception:
        return ""

    best_url = ""
    best_score = 0.0
    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        cand_title = str(item.get("title") or "").strip()
        if not url.startswith("https://"):
            continue
        host = (urlsplit(url).hostname or "").lower()
        if not host or "news.google.com" in host or "duckduckgo.com" in host:
            continue
        score = _title_match_score(clean_title, cand_title)
        if score > best_score:
            best_score = score
            best_url = url

    if best_score < 0.55 or not best_url:
        return ""
    validated = validate_scrape_url(best_url)
    if not validated.get("valid"):
        return ""
    return str(validated.get("url") or best_url)
