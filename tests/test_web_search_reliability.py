import json
from datetime import datetime
from unittest.mock import Mock

import requests

from xiaozhi.mcp import tool_helpers
from xiaozhi.services import (
    external_info_service,
    news_service,
    scraper_service,
    source_detail_service,
)
from xiaozhi.services.web_search import (
    classify_scrape_error,
    clear_web_search_caches,
    extract_metadata_fallback,
    resolve_news_article_url,
)


def setup_function():
    clear_web_search_caches()


def teardown_function():
    clear_web_search_caches()


def test_extract_metadata_fallback_prefers_jsonld_then_og_description():
    jsonld_html = """
    <html><head>
      <meta property="og:title" content="Berita Ekonomi Nasional">
      <meta property="og:description" content="Ringkasan pendek saja yang cukup panjang untuk metadata.">
      <script type="application/ld+json">
        {"@graph": [{"@type": "NewsArticle", "articleBody": "Pemerintah mengumumkan kebijakan ekonomi baru untuk menjaga stabilitas harga pangan nasional dan mendukung pertumbuhan industri daerah selama tahun berjalan."}]}
      </script>
    </head><body></body></html>
    """
    res = extract_metadata_fallback(jsonld_html)
    assert res["source_type"] == "jsonld_article"
    assert res["title"] == "Berita Ekonomi Nasional"
    assert "kebijakan ekonomi baru" in res["content"]

    meta_only_html = """
    <html><head>
      <title>Halaman SPA Modern</title>
      <meta property="og:description" content="Aplikasi web layanan informasi publik daerah yang menampilkan data statistik terbaru secara interaktif.">
    </head><body><div id="root"></div></body></html>
    """
    res2 = extract_metadata_fallback(meta_only_html)
    assert res2["source_type"] == "meta_excerpt"
    assert "informasi publik daerah" in res2["content"]
    assert extract_metadata_fallback("<html><body></body></html>") == {}


def test_classify_scrape_error_clear_messages():
    assert "Timeout" in classify_scrape_error(requests.exceptions.Timeout("timed out"))
    assert "SSL" in classify_scrape_error(requests.exceptions.SSLError("cert verify failed"))
    assert "DNS" in classify_scrape_error(
        requests.exceptions.ConnectionError("Failed to resolve 'xiaozi.me' (NameResolutionError)")
    )
    assert "429" in classify_scrape_error(
        requests.exceptions.HTTPError(response=Mock(status_code=429))
    )
    assert "403" in classify_scrape_error(
        requests.exceptions.HTTPError(response=Mock(status_code=403))
    )
    unknown = classify_scrape_error(requests.exceptions.HTTPError("boom without response"))
    assert "Unknown" not in unknown
    assert "tanpa status" in unknown or "boom" in unknown


def test_resolve_news_article_url_for_non_kompas_and_read_search_result_429(monkeypatch):
    monkeypatch.setattr(
        "xiaozhi.services.web_search.resolver.validate_scrape_url",
        lambda url: {"valid": True, "url": url},
    )
    monkeypatch.setattr(
        tool_helpers,
        "_search_duckduckgo",
        lambda query, max_results=4, timeout=3.0: [
            {
                "title": "Berita Harga Pangan Hari Ini",
                "url": "https://news.google.com/rss/articles/skip-me",
            },
            {
                "title": "Pemerintah Jaga Harga Pangan Nasional Stabil - Detik",
                "url": "https://news.detik.com/berita/d-123456/pemerintah-jaga-harga-pangan",
            },
        ],
    )
    resolved = resolve_news_article_url("Pemerintah Jaga Harga Pangan Nasional Stabil - detikNews", "detikNews")
    assert resolved == "https://news.detik.com/berita/d-123456/pemerintah-jaga-harga-pangan"

    class Store:
        def list_chat_history(self, owner_id, **kwargs):
            return [{
                "owner_id": 7,
                "slot_number": 1,
                "source": "mcp_tool",
                "tool_name": "search_news",
                "request_id": "req-news",
                "response_payload": json.dumps({
                    "success": True,
                    "results": [{
                        "title": "Pemerintah Jaga Harga Pangan Nasional Stabil - detikNews",
                        "source": "detikNews",
                        "url": "https://news.google.com/rss/articles/wrapped",
                    }],
                }),
            }]

    monkeypatch.setattr(
        scraper_service,
        "scrape_url",
        lambda url, max_length=6000: {
            "success": False,
            "error": "Website membatasi permintaan sementara (HTTP 429 Rate Limit).",
        },
    )
    detail = source_detail_service.read_search_result(Store(), 7, 1, 1, "req-news")
    assert detail["status"] == "rate_limited"
    assert detail["url"] == resolved
    assert detail["index_url"] == "https://news.google.com/rss/articles/wrapped"


def test_wikipedia_falls_back_to_keyword_search_for_long_query(monkeypatch):
    def fake_get(url, headers=None, timeout=8):
        resp = Mock()
        if "page/summary/Sejarah_asal-usul_Amerika_Serikat" in url:
            resp.status_code = 404
        elif "action=opensearch" in url:
            resp.status_code = 200
            resp.json.return_value = ["Sejarah asal-usul Amerika Serikat", [], [], []]
        elif "action=query&list=search" in url:
            assert "Amerika" in url
            resp.status_code = 200
            resp.json.return_value = {
                "query": {
                    "search": [{
                        "title": "Sejarah Amerika Serikat",
                        "pageid": 42,
                        "snippet": "<span>Sejarah Amerika Serikat</span> dimulai dari kolonisasi.",
                    }]
                }
            }
        elif "page/summary/Sejarah_Amerika_Serikat" in url:
            resp.status_code = 200
            resp.json.return_value = {
                "title": "Sejarah Amerika Serikat",
                "description": "Sejarah negara",
                "extract": "Sejarah Amerika Serikat mencakup perkembangan sejak masa kolonial.",
                "content_urls": {"desktop": {"page": "https://id.wikipedia.org/wiki/Sejarah_Amerika_Serikat"}},
            }
        else:
            raise AssertionError(f"Unexpected URL: {url}")
        return resp

    monkeypatch.setattr(external_info_service.requests, "get", fake_get)
    result = external_info_service.search_wikipedia_data("Sejarah asal-usul Amerika Serikat", lang="id")
    assert result["success"] is True
    assert result["title"] == "Sejarah Amerika Serikat"
    assert "masa kolonial" in result["summary"]


def test_search_latest_news_falls_back_from_today_to_week(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return cls(2026, 12, 23, 12, tzinfo=tz)

    five_days_ago = news_service._published("Fri, 18 Dec 2026 08:00:00 GMT")
    monkeypatch.setattr(news_service, "datetime", Clock)
    monkeypatch.setattr(
        news_service,
        "_feed_items",
        lambda url, publisher="", domain="", params=None: (
            [{
                "title": "Google Gemini Update Baru",
                "source": "ANTARA",
                "publisher_domain": "antaranews.com",
                "url": "https://www.antaranews.com/berita/555/gemini-update",
                "published_at": five_days_ago,
                "snippet": "Ringkasan berita Gemini.",
            }] if domain == "antaranews.com" else []
        ),
    )
    monkeypatch.setattr(news_service, "_read_article", lambda entry: {"article_excerpt": "Isi artikel Gemini."})
    result = news_service.search_latest_news("Google Gemini hari ini")
    assert result["success"] is True
    assert result["period"] == "7_hari"
    assert result["fallback_from_period"] == "hari_ini"
    assert "Belum ada berita pada periode hari_ini" in result["message"]
