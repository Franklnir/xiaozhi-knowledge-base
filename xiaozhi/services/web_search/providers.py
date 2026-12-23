"""Lightweight parallel providers for web search and direct publisher news."""

import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests

from xiaozhi.services.news_service import PUBLISHER_FEEDS, _feed_items

_WIKI_URL = "https://id.wikipedia.org/w/api.php"
_WIKI_HEADERS = {"User-Agent": "XiaozhiDeepSearch/1.0"}
_STOP_WORDS = {
    "yang", "dan", "di", "ke", "dari", "untuk", "dengan", "pada", "ini", "itu",
    "apa", "siapa", "kapan", "dimana", "bagaimana", "berita", "terbaru", "terkini",
    "hari", "saat", "tentang", "info", "cari", "tolong", "coba", "dong",
}


def fetch_wikipedia_intro(query: str, timeout: float = 2.5) -> list[dict[str, Any]]:
    """Fetch top Indonesian Wikipedia intro summary for formal background context."""
    try:
        wr = requests.get(
            _WIKI_URL,
            params={
                "action": "query",
                "list": "search",
                "srsearch": query,
                "format": "json",
                "utf8": 1,
                "srlimit": 1,
            },
            headers=_WIKI_HEADERS,
            timeout=timeout,
        )
        if wr.status_code != 200:
            return []
        hits = wr.json().get("query", {}).get("search", [])[:1]
        if not hits:
            return []
        pageid = hits[0]["pageid"]
        er = requests.get(
            _WIKI_URL,
            params={
                "action": "query",
                "prop": "extracts",
                "pageids": pageid,
                "explaintext": 1,
                "exintro": 1,
                "format": "json",
            },
            headers=_WIKI_HEADERS,
            timeout=timeout,
        )
        if er.status_code != 200:
            return []
        pages = er.json().get("query", {}).get("pages", {})
        extract = pages.get(str(pageid), {}).get("extract", "")
        if not extract or len(extract) <= 40:
            return []
        return [{
            "title": hits[0]["title"],
            "url": f"https://id.wikipedia.org/?curid={pageid}",
            "snippet": extract[:1000],
            "source": "Wikipedia Ensiklopedia",
            "is_deep_content": True,
        }]
    except Exception:
        return []


def fetch_google_news_rss(query: str, limit: int = 3, timeout: float = 2.5) -> list[dict[str, Any]]:
    """Fetch Google News RSS headlines as broad coverage fallback."""
    results: list[dict[str, Any]] = []
    try:
        url = f"https://news.google.com/rss/search?q={urllib.parse.quote(query)}&hl=id&gl=ID&ceid=ID:id"
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
        if resp.status_code != 200:
            return []
        items = re.findall(r"<item>(.*?)</item>", resp.text, re.DOTALL)
        for item in items[:limit]:
            t = re.search(r"<title>(.*?)</title>", item)
            l = re.search(r"<link>(.*?)</link>", item)
            d = re.search(r"<description>(.*?)</description>", item, re.DOTALL)
            src = re.search(r"<source.*?>(.*?)</source>", item)
            if t and l:
                raw_desc = re.sub(r"<[^>]+>", "", d.group(1)) if d else ""
                clean_desc = re.sub(r"&[a-zA-Z]+;", " ", raw_desc).strip()
                results.append({
                    "title": t.group(1),
                    "url": l.group(1),
                    "snippet": clean_desc[:300],
                    "source": src.group(1) if src else "Berita Terkini",
                    "is_deep_content": False,
                })
    except Exception:
        return []
    return results


def _query_terms(query: str) -> set[str]:
    tokens = {w for w in re.findall(r"\w+", (query or "").casefold()) if len(w) >= 3}
    return tokens - _STOP_WORDS


def fetch_direct_publisher_news(
    query: str,
    limit: int = 3,
    deadline_seconds: float = 2.3,
) -> list[dict[str, Any]]:
    """Reuse configured Indonesian publisher RSS feeds to obtain direct, scrapeable article URLs."""
    terms = _query_terms(query)
    if not terms:
        return []

    collected: list[dict[str, Any]] = []
    pool = ThreadPoolExecutor(max_workers=len(PUBLISHER_FEEDS))
    futures = [
        pool.submit(_feed_items, feed_url, publisher, domain)
        for publisher, (feed_url, domain) in PUBLISHER_FEEDS.items()
    ]
    try:
        for fut in as_completed(futures, timeout=deadline_seconds):
            try:
                collected.extend(fut.result() or [])
            except Exception:
                continue
    except Exception:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    matched: list[tuple[int, float, dict[str, Any]]] = []
    for item in collected:
        haystack = f"{item.get('title', '')} {item.get('snippet', '')}".casefold()
        words = set(re.findall(r"\w+", haystack))
        overlap = len(terms & words)
        if overlap == 0:
            continue
        # Require stronger match for multi-word queries so irrelevant headlines don't sneak in
        if len(terms) >= 2 and overlap < 2:
            continue
        pub_dt = item.get("published_at")
        ts = pub_dt.timestamp() if pub_dt is not None else 0.0
        matched.append((overlap, ts, {
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "snippet": item.get("snippet", "")[:350],
            "source": item.get("source") or "Berita Langsung",
            "date": pub_dt.isoformat() if pub_dt is not None else "",
            "is_direct_news": True,
            "is_deep_content": False,
        }))

    matched.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [row[2] for row in matched[:limit]]
