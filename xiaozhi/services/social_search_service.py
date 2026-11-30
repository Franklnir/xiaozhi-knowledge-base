"""Find public social pages through a web index without impersonating platform APIs."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlsplit


PLATFORMS = {
    "instagram": ("Instagram", ("instagram.com",)),
    "x": ("X", ("x.com", "twitter.com")),
    "reddit": ("Reddit", ("reddit.com",)),
    "facebook": ("Facebook", ("facebook.com",)),
    "threads": ("Threads", ("threads.com", "threads.net")),
    "tiktok": ("TikTok", ("tiktok.com",)),
    "youtube": ("YouTube", ("youtube.com",)),
    "linkedin": ("LinkedIn", ("linkedin.com",)),
    "bluesky": ("Bluesky", ("bsky.app",)),
    "mastodon": ("Mastodon", ("mastodon.social",)),
    "pinterest": ("Pinterest", ("pinterest.com",)),
    "tumblr": ("Tumblr", ("tumblr.com",)),
    "telegram": ("Telegram", ("t.me",)),
    "snapchat": ("Snapchat", ("snapchat.com",)),
}
ALIASES = {"twitter": "x", "twitter/x": "x", "fb": "facebook", "ig": "instagram"}


def _platform_for_url(url: str, expected: str) -> bool:
    try:
        parsed = urlsplit(url)
        domains = PLATFORMS[expected][1]
        host = (parsed.hostname or "").lower()
        return (parsed.scheme == "https" and parsed.port in (None, 443)
                and parsed.username is None and parsed.password is None
                and parsed.path not in ("", "/")
                and any(host == domain or host.endswith("." + domain) for domain in domains))
    except ValueError:
        return False


def search_social_public(query: str, platform: str = "all", max_results: int = 5) -> dict:
    """Return domain-checked index links; never claim direct access to a social post."""
    from xiaozhi.mcp.tool_helpers import _search_duckduckgo

    selected = ALIASES.get((platform or "all").lower().strip(), (platform or "all").lower().strip())
    if selected != "all" and selected not in PLATFORMS:
        return {"success": False, "status": "unsupported_platform", "platform": platform,
                "supported_platforms": list(PLATFORMS), "results": [],
                "message": "Platform belum didukung. Pilih nama dari supported_platforms."}
    keys = list(PLATFORMS) if selected == "all" else [selected]
    count = max(1, min(int(max_results or 5), 10))

    def search_one(key):
        name, domains = PLATFORMS[key]
        # One request per platform keeps source labels truthful and avoids broad OR queries.
        try:
            found, source_status = _search_duckduckgo(f"site:{domains[0]} {query}",
                                                       min(10, count + 3), with_status=True, timeout=4)
        except Exception:
            return key, ([], "source_unavailable")
        results = []
        for item in found:
            url = str(item.get("url") or "")
            if _platform_for_url(url, key):
                results.append({"platform": name, "title": str(item.get("title") or "")[:200],
                                "url": url, "discussion_snippet": str(item.get("snippet") or "")[:300],
                                "content_level": "search_index_snippet"})
        return key, (results, source_status)

    with ThreadPoolExecutor(max_workers=min(4, len(keys))) as pool:
        groups = dict(pool.map(search_one, keys))
    # Round robin gives several platforms a chance to appear in a small response.
    results, seen = [], set()
    for offset in range(count):
        for key in keys:
            group = groups[key][0]
            if offset < len(group) and group[offset]["url"] not in seen:
                results.append(group[offset])
                seen.add(group[offset]["url"])
                if len(results) >= count:
                    break
        if len(results) >= count:
            break
    source_statuses = {key: groups[key][1] for key in keys}
    unavailable = any(status != "ok" for status in source_statuses.values())
    status = ("partial_results" if unavailable else "ok") if results else (
        "source_unavailable" if all(status != "ok" for status in source_statuses.values())
        else "partial_unavailable" if unavailable else "no_results")
    return {"success": bool(results), "status": status,
            "platform": selected, "query": query, "checked_at": datetime.now(timezone.utc).isoformat(),
            "searched_platforms": keys, "source_statuses": source_statuses, "results": results,
            "coverage_note": "Hanya halaman publik yang masuk indeks web. Akun privat, posting baru, dan isi penuh mungkin tidak tersedia.",
            "message": f"Ditemukan {len(results)} tautan publik terindeks." if results else
                       "Indeks web sedang tidak tersedia." if status == "source_unavailable" else
                       "Tidak ada tautan publik terindeks yang cocok."}
