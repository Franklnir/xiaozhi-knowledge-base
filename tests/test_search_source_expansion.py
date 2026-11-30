from datetime import datetime, timezone
from unittest.mock import Mock

from xiaozhi.services import news_service, repo_search_service, social_search_service
from xiaozhi.services import youtube_research_service as youtube_news


def test_social_search_keeps_only_expected_platform_links(monkeypatch):
    from xiaozhi.mcp import tool_helpers

    monkeypatch.setattr(tool_helpers, "_search_duckduckgo", lambda *_, **__: ([
        {"title": "Ad", "url": "https://duckduckgo.com/y.js?ad=1", "snippet": ""},
        {"title": "Wrong site", "url": "https://reddit.com.evil.test/post", "snippet": ""},
        {"title": "Post", "url": "https://www.reddit.com/r/esp32/comments/abc/post/", "snippet": "Public excerpt"},
    ], "ok"))
    result = social_search_service.search_social_public("ESP32", "reddit", 3)
    assert result["status"] == "ok"
    assert [item["title"] for item in result["results"]] == ["Post"]
    assert result["results"][0]["content_level"] == "search_index_snippet"
    assert social_search_service.search_social_public("ESP32", "unknown")["status"] == "unsupported_platform"


def test_social_search_all_checks_every_supported_platform(monkeypatch):
    from xiaozhi.mcp import tool_helpers

    queries = []

    def search(query, _count, **_):
        queries.append(query)
        return [], "ok"

    monkeypatch.setattr(tool_helpers, "_search_duckduckgo", search)
    result = social_search_service.search_social_public("ESP32", "all")
    assert set(result["searched_platforms"]) == set(social_search_service.PLATFORMS)
    assert len(queries) == len(social_search_service.PLATFORMS)
    assert result["status"] == "no_results"


def test_social_search_reports_index_failure_separately(monkeypatch):
    from xiaozhi.mcp import tool_helpers

    monkeypatch.setattr(tool_helpers, "_search_duckduckgo", lambda *_, **__: ([], "source_unavailable"))
    result = social_search_service.search_social_public("ESP32", "reddit")
    assert result["status"] == "source_unavailable"
    assert result["source_statuses"]["reddit"] == "source_unavailable"


def test_github_search_uses_official_api_and_filters_urls(monkeypatch):
    response = Mock(status_code=200)
    response.json.return_value = {"total_count": 2, "items": [
        {"full_name": "maker/voice-esp32", "html_url": "https://github.com/maker/voice-esp32",
         "description": "Voice project", "private": False, "stargazers_count": 3,
         "language": "Python", "updated_at": "2026-11-30T10:00:00Z", "pushed_at": "2026-11-30T09:00:00Z"},
        {"full_name": "bad/repo", "html_url": "https://github.com.evil.test/bad/repo", "private": False},
    ]}
    request = Mock(return_value=response)
    monkeypatch.setattr(repo_search_service.requests, "get", request)
    result = repo_search_service.search_public_repositories("esp32 voice", 5)
    assert result["results"][0]["full_name"] == "maker/voice-esp32"
    assert len(result["results"]) == 1
    assert request.call_args.args[0] == repo_search_service.ENDPOINT
    assert request.call_args.kwargs["params"]["q"] == "esp32 voice"
    response.status_code = 403
    assert repo_search_service.search_public_repositories("esp32")["status"] == "rate_limited"


def test_kompas_filter_rejects_other_publishers(monkeypatch):
    now = datetime.now(news_service.WIB)
    row = lambda source: {"title": "Teknologi baru", "source": source,
                          "url": "https://news.google.com/articles/example", "publisher_domain": "",
                          "published_at": now, "snippet": ""}
    calls = []

    def feed(url, publisher="", domain="", params=None):
        calls.append((url, params))
        return [row("Kompas.com"), row("Other News")]

    monkeypatch.setattr(news_service, "_feed_items", feed)
    result = news_service.search_latest_news("teknologi", publisher="kompas")
    assert [item["source"] for item in result["results"]] == ["Kompas.com"]
    assert len(calls) == 1
    assert "site:kompas.com" in calls[0][1]["q"]
    assert result["articles_read"] == 0


def test_youtube_news_requires_verified_second_precision(monkeypatch):
    from xiaozhi.services import youtube_playback_service as playback

    now = datetime.now(timezone.utc)
    recent = now.replace(microsecond=0)
    old = recent.replace(year=recent.year - 1)
    entries = [
        {"id": "aaaaaaaaaaa", "title": "Newest", "published_at": recent.isoformat()},
        {"id": "bbbbbbbbbbb", "title": "Old", "published_at": old.isoformat()},
        {"id": "ccccccccccc", "title": "Undated"},
    ]
    monkeypatch.setattr(youtube_news, "search_youtube_candidates", lambda *_: (entries, "youtube_data_api"))
    monkeypatch.setattr(playback, "_enrich", lambda entry: entry)
    result = youtube_news.search_youtube_news("berita teknologi", max_age_seconds=60)
    assert result["status"] == "ok"
    assert [item["title"] for item in result["results"]] == ["Newest"]
    assert result["results"][0]["content_level"] == "video_metadata_only"
    assert result["candidates_checked"] == 3


def test_youtube_news_uses_its_own_optional_api_key(monkeypatch):
    search = Mock(return_value=([], "youtube_data_api"))
    monkeypatch.setenv("YOUTUBE_NEWS_DATA_API_KEY", "news-only-key")
    monkeypatch.setattr(youtube_news, "search_youtube_candidates", search)
    result = youtube_news.search_youtube_news("berita teknologi", max_age_seconds=1)
    assert result["status"] == "no_verified_recent_video"
    assert search.call_args.kwargs == {"api_key": "news-only-key"}
