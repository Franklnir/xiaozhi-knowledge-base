"""Read-only public GitHub repository search."""

import os
from datetime import datetime, timezone
from urllib.parse import urlsplit

import requests


ENDPOINT = "https://api.github.com/search/repositories"
SORTS = {"best_match", "updated", "stars", "forks"}


def search_public_repositories(query: str, max_results: int = 5, sort_by: str = "best_match") -> dict:
    sort_by = (sort_by or "best_match").strip().lower()
    if sort_by not in SORTS:
        return {"success": False, "status": "invalid_sort", "results": [],
                "message": "Urutan harus best_match, updated, stars, atau forks."}
    count = max(1, min(int(max_results or 5), 10))
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Xiaozhi-Public-Repo-Search"}
    token = os.getenv("GITHUB_SEARCH_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    params = {"q": query, "per_page": count, "page": 1}
    if sort_by != "best_match":
        params.update(sort=sort_by, order="desc")
    try:
        response = requests.get(ENDPOINT, params=params, headers=headers, timeout=(3, 8))
        if response.status_code in (403, 429):
            return {"success": False, "status": "rate_limited", "results": [],
                    "message": "Batas pencarian GitHub tercapai. Coba lagi nanti."}
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError):
        return {"success": False, "status": "source_unavailable", "results": [],
                "message": "Pencarian GitHub sementara tidak tersedia."}

    results = []
    for item in payload.get("items", [])[:count]:
        url = str(item.get("html_url") or "")
        parsed = urlsplit(url)
        if item.get("private") or parsed.scheme != "https" or parsed.hostname != "github.com":
            continue
        if not item.get("full_name") or parsed.path.count("/") != 2:
            continue
        results.append({
            "full_name": item["full_name"], "title": item["full_name"], "url": url,
            "description": str(item.get("description") or "")[:400],
            "language": item.get("language"), "stars": item.get("stargazers_count"),
            "updated_at": item.get("updated_at"), "pushed_at": item.get("pushed_at"),
            "archived": bool(item.get("archived")),
            "source": "GitHub REST API", "content_level": "repository_metadata",
        })
    return {"success": bool(results), "status": "ok" if results else "no_results",
            "query": query, "sort_by": sort_by, "checked_at": datetime.now(timezone.utc).isoformat(),
            "total_count": payload.get("total_count", 0),
            "incomplete_results": bool(payload.get("incomplete_results")),
            "results": results,
            "message": f"Ditemukan {len(results)} repo publik." if results else "Tidak ditemukan repo publik yang cocok."}
