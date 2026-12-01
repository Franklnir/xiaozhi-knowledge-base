"""Read-only public GitHub repository search."""

import base64
import binascii
import os
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

import requests


ENDPOINT = "https://api.github.com/search/repositories"
SORTS = {"best_match", "updated", "stars", "forks"}
_REPO_PART = re.compile(r"[A-Za-z0-9_.-]+")


def _headers() -> dict:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Xiaozhi-Public-Repo-Search"}
    token = os.getenv("GITHUB_SEARCH_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def search_public_repositories(query: str, max_results: int = 5, sort_by: str = "best_match") -> dict:
    sort_by = (sort_by or "best_match").strip().lower()
    if sort_by not in SORTS:
        return {"success": False, "status": "invalid_sort", "results": [],
                "message": "Urutan harus best_match, updated, stars, atau forks."}
    count = max(1, min(int(max_results or 5), 10))
    headers = _headers()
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


def read_public_repository(url: str, max_chars: int = 6000) -> dict:
    """Read metadata and README through fixed GitHub API endpoints, never run repo code."""
    parsed = urlsplit(url or "")
    parts = parsed.path.strip("/").split("/")
    if (parsed.scheme != "https" or parsed.hostname != "github.com" or len(parts) != 2
            or not all(part not in (".", "..") and _REPO_PART.fullmatch(part) for part in parts)):
        return {"success": False, "status": "invalid_repo_url", "message": "Gunakan tautan repo publik GitHub."}
    owner, repo = parts
    api_url = f"https://api.github.com/repos/{owner}/{repo}"
    try:
        info = requests.get(api_url, headers=_headers(), timeout=(3, 8), allow_redirects=False)
        if info.status_code in (403, 429):
            return {"success": False, "status": "rate_limited", "message": "Batas akses GitHub tercapai."}
        if info.status_code == 404:
            return {"success": False, "status": "not_found", "message": "Repo publik tidak ditemukan."}
        info.raise_for_status()
        metadata = info.json()
        if metadata.get("private"):
            return {"success": False, "status": "not_public", "message": "Repo tidak publik."}
        readme = requests.get(api_url + "/readme", headers=_headers(), timeout=(3, 8),
                              allow_redirects=False)
    except (requests.RequestException, ValueError):
        return {"success": False, "status": "source_unavailable", "message": "GitHub sementara tidak tersedia."}

    excerpt, readme_status, readme_url = "", "unavailable", ""
    if readme.status_code == 200:
        try:
            payload = readme.json()
            if payload.get("encoding") == "base64" and int(payload.get("size") or 0) <= 1_000_000:
                decoded = base64.b64decode(payload.get("content") or "").decode("utf-8", errors="replace")
                excerpt = decoded[:max(1000, min(int(max_chars or 6000), 12000))]
                readme_status = "ok" if excerpt else "empty"
                candidate = str(payload.get("html_url") or "")
                if urlsplit(candidate).scheme == "https" and urlsplit(candidate).hostname == "github.com":
                    readme_url = candidate
        except (ValueError, TypeError, binascii.Error):
            pass
    elif readme.status_code == 404:
        readme_status = "not_found"
    elif readme.status_code in (403, 429):
        readme_status = "rate_limited"
    return {"success": True, "status": "ok" if excerpt else "metadata_only",
            "title": metadata.get("full_name", f"{owner}/{repo}"),
            "url": metadata.get("html_url", url), "description": metadata.get("description") or "",
            "language": metadata.get("language"), "stars": metadata.get("stargazers_count"),
            "updated_at": metadata.get("updated_at"), "pushed_at": metadata.get("pushed_at"),
            "readme_excerpt": excerpt, "readme_url": readme_url,
            "readme_status": readme_status, "content_level": "readme_excerpt" if excerpt else "repository_metadata",
            "message": "README berhasil dibaca; kode belum diaudit." if excerpt
                       else "Metadata repo tersedia, tetapi README belum bisa dibaca."}
