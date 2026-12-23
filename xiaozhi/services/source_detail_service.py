"""Open a numbered result from the account's own recent MCP search history."""

import json
from urllib.parse import urlsplit

SEARCH_TOOLS = {
    "search_web", "search_web_deep", "search_news", "search_social_media",
    "search_github_repositories", "search_youtube_news", "search_wikipedia",
}


def _payload(row: dict) -> dict:
    value = row.get("response_payload")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _candidates(tool_name: str, payload: dict) -> list[dict]:
    if tool_name == "search_wikipedia":
        return ([{"title": payload.get("title"), "url": payload.get("source_url")}]
                if payload.get("success") and payload.get("source_url") else [])
    items = payload.get("results") or []
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def read_search_result(store, owner_id: int, slot: int, number: int = 1,
                       search_request_id: str = "", max_chars: int = 6000) -> dict:
    """Resolve only the caller's own search result; never trust a supplied URL."""
    from xiaozhi.services.repo_search_service import read_public_repository
    from xiaozhi.services.scraper_service import scrape_url

    try:
        index = int(number)
        limit = max(1000, min(int(max_chars or 6000), 12000))
    except (TypeError, ValueError):
        return {"success": False, "status": "invalid_selection", "message": "Nomor hasil tidak valid."}
    if not 1 <= index <= 10 or len(search_request_id or "") > 80:
        return {"success": False, "status": "invalid_selection", "message": "Nomor atau ID pencarian tidak valid."}
    if not store or owner_id is None:
        return {"success": False, "status": "session_required", "message": "Sesi akun diperlukan."}
    slot_number = int(slot or 1)
    try:
        history = store.list_chat_history(int(owner_id), limit=60, slot_number=slot_number, strict_slot=True)
    except Exception:
        return {"success": False, "status": "history_unavailable", "message": "Riwayat pencarian tidak tersedia."}

    selected_row, selected_payload = None, None
    for row in history:
        if int(row.get("owner_id") or -1) != int(owner_id) or int(row.get("slot_number") or 1) != slot_number:
            continue
        if row.get("source") != "mcp_tool" or row.get("tool_name") not in SEARCH_TOOLS:
            continue
        if search_request_id and row.get("request_id") != search_request_id:
            continue
        selected_row, selected_payload = row, _payload(row)
        break
    if selected_row is None:
        return {"success": False, "status": "search_not_found",
                "message": "Pencarian itu tidak ditemukan pada riwayat perangkat ini. Cari ulang topiknya."}
    candidates = _candidates(selected_row["tool_name"], selected_payload)
    if index > len(candidates):
        return {"success": False, "status": "result_not_found", "available_results": len(candidates),
                "message": "Nomor hasil tidak tersedia pada pencarian itu."}
    item = candidates[index - 1]
    url = str(item.get("url") or item.get("source_url") or "")
    if not url.startswith("https://"):
        return {"success": False, "status": "source_url_missing",
                "message": "Hasil ini tidak memiliki tautan publik yang bisa dibaca."}
    source_tool = selected_row["tool_name"]
    original_url = url
    title = str(item.get("title") or "")[:250]
    host = (urlsplit(url).hostname or "").lower()
    if source_tool == "search_news" and host == "news.google.com":
        from xiaozhi.services.web_search.resolver import resolve_news_article_url

        url = resolve_news_article_url(title, str(item.get("source") or ""))
        if not url:
            return {"success": False, "status": "headline_only", "title": title,
                    "url": original_url, "snippet": str(item.get("snippet") or "")[:500],
                    "message": "Tautan artikel asli belum ditemukan; hanya judul dan cuplikan feed yang tersedia."}

    if source_tool == "search_github_repositories" or host == "github.com":
        detail = read_public_repository(url, max_chars=limit)
        detail["content"] = detail.pop("readme_excerpt", "")
    else:
        from xiaozhi.services.web_search import article_cache

        cached = article_cache.get(url)
        if isinstance(cached, dict) and cached.get("content"):
            full_text = str(cached["content"])
            detail = {
                "success": True,
                "status": "ok",
                "title": cached.get("title") or title,
                "url": cached.get("url") or url,
                "content": full_text[:limit],
                "content_level": cached.get("source_type") or "web_article",
                "word_count": len(full_text[:limit].split()),
                "is_truncated": len(full_text) > limit,
                "cache_hit": True,
                "message": "Konten sumber berhasil dibaca dari cache.",
            }
        else:
            page = scrape_url(url, max_length=limit)
            error = str(page.get("error") or "Sumber tidak bisa dibaca.")[:200]
            failure_status = (
                "rate_limited" if "HTTP 429" in error else
                "source_blocked" if "HTTP 403" in error or "HTTP 401" in error or "Akses ditolak" in error else
                "content_unavailable" if "Tidak ada teks" in error else
                "source_unavailable"
            )
            detail = ({"success": True, "status": "ok", "title": page.get("title") or title,
                       "url": page.get("url") or url, "content": page.get("content") or "",
                       "content_level": page.get("source_type") or "web_article",
                       "word_count": page.get("word_count"),
                       "is_truncated": bool(page.get("is_truncated")),
                       "message": "Konten sumber berhasil dibaca."} if page.get("success") else
                      {"success": False, "status": failure_status, "title": title,
                       "url": url, "message": error})
    detail["number"] = index
    detail["search_request_id"] = selected_row.get("request_id") or ""
    detail["search_tool"] = source_tool
    detail["source_label"] = item.get("source") or item.get("platform") or item.get("channel") or ""
    detail["published_at"] = item.get("date") or item.get("published_at_wib") or ""
    if url != original_url:
        detail["index_url"] = original_url
    return detail
