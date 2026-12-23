import time
from datetime import UTC, datetime
from unittest.mock import Mock

from xiaozhi.mcp import tool_helpers
from xiaozhi.services import scraper_service, source_detail_service
from xiaozhi.services.web_search import (
    TTLCache,
    article_cache,
    clear_web_search_caches,
    extract_clean_article_text,
    fetch_bounded_html,
    fetch_direct_publisher_news,
    search_cache,
)


def setup_function():
    clear_web_search_caches()


def teardown_function():
    clear_web_search_caches()


def test_ttl_cache_expires_and_bounds_entries():
    now = [100.0]
    cache = TTLCache(max_entries=2, default_ttl=10.0, clock=lambda: now[0])
    cache.set("a", {"items": [1]})
    cache.set("b", {"items": [2]})
    # Mutating returned copy must not mutate cache
    val = cache.get("a")
    val["items"].append(99)
    assert cache.get("a") == {"items": [1]}

    # Adding c evicts least-recently-used key ("b" because "a" was just read)
    cache.set("c", {"items": [3]})
    assert cache.get("b") is None
    assert cache.get("a") == {"items": [1]}
    assert cache.get("c") == {"items": [3]}

    # TTL expiry
    now[0] += 11.0
    assert cache.get("a") is None
    assert len(cache) == 0


def test_fetch_bounded_html_caps_bytes_and_rejects_non_html(monkeypatch):
    class FakeResp:
        def __init__(self, chunks, content_type="text/html; charset=utf-8", status_code=200):
            self._chunks = chunks
            self.headers = {"content-type": content_type}
            self.status_code = status_code
            self.encoding = "utf-8"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_content(self, chunk_size=16384):
            for ch in self._chunks:
                yield ch

    monkeypatch.setattr(
        "xiaozhi.services.web_search.fetch.validate_scrape_url",
        lambda url: {"valid": True, "url": url},
    )
    big_chunks = [b"a" * 16384 for _ in range(40)]  # 640 KB
    monkeypatch.setattr(
        "xiaozhi.services.web_search.fetch.requests.get",
        lambda *args, **kwargs: FakeResp(big_chunks),
    )
    html = fetch_bounded_html("https://example.org/huge", max_bytes=50_000)
    assert html is not None
    assert len(html) == 50_000

    monkeypatch.setattr(
        "xiaozhi.services.web_search.fetch.requests.get",
        lambda *args, **kwargs: FakeResp([b"%PDF-1.7"], content_type="application/pdf"),
    )
    assert fetch_bounded_html("https://example.org/file.pdf") is None


def test_extract_clean_article_text_strips_noise():
    html = """
    <html><body>
      <header>Menu Navigasi Situs</header>
      <article>
        <h1>Judul Berita Teknologi Nasional</h1>
        <nav>Breadcrumb panjang yang tidak relevan</nav>
        <p>Pemerintah resmi meluncurkan program jaringan fiber optik baru di berbagai wilayah timur Indonesia.</p>
        <p>Program ini menargetkan percepatan layanan pendidikan, kesehatan, dan ekonomi digital bagi masyarakat luas.</p>
        <aside class="related">Baca juga artikel promosi lainnya</aside>
        <script>console.log("tracking")</script>
      </article>
      <footer>Copyright 2026</footer>
    </body></html>
    """
    text = extract_clean_article_text(html)
    assert "Pemerintah resmi meluncurkan program jaringan fiber optik baru" in text
    assert "percepatan layanan pendidikan" in text
    assert "tracking" not in text
    assert "Baca juga artikel promosi" not in text
    assert "Breadcrumb" not in text


def test_fetch_direct_publisher_news_filters_matches_and_obeys_deadline(monkeypatch):
    now = datetime.now(UTC)

    def fake_feed(url, publisher="", domain="", params=None):
        if domain == "antaranews.com":
            return [{
                "title": "Harga Beras Stabil di Pasar Tradisional",
                "snippet": "Pantauan harga beras hari ini tetap terkendali di Jakarta.",
                "url": "https://www.antaranews.com/berita/123/harga-beras-stabil",
                "source": "ANTARA",
                "published_at": now,
            }]
        if domain == "cnbcindonesia.com":
            time.sleep(1.5)
            return []
        return []

    monkeypatch.setattr("xiaozhi.services.web_search.providers._feed_items", fake_feed)
    start = time.monotonic()
    items = fetch_direct_publisher_news("harga beras hari ini", limit=3, deadline_seconds=0.4)
    elapsed = time.monotonic() - start
    assert elapsed < 1.2
    assert len(items) == 1
    assert items[0]["url"].startswith("https://www.antaranews.com/")
    assert items[0]["is_direct_news"] is True


def test_deep_web_search_parallel_deadline_news_reading_and_cache(monkeypatch):
    calls = {"ddg": 0, "scrape": 0}

    def slow_wiki(query):
        time.sleep(1.5)
        return [{"title": "Wiki", "url": "https://id.wikipedia.org/?curid=1", "snippet": "Wiki text", "is_deep_content": True}]

    def fast_ddg(query, max_results=6):
        calls["ddg"] += 1
        return [{
            "title": "Portal Resmi",
            "url": "https://example.go.id/info",
            "snippet": "Ringkasan awal portal resmi.",
            "source": "DuckDuckGo Web",
            "is_deep_content": False,
        }]

    def fast_direct_news(query, limit=3):
        return [{
            "title": "Berita Langsung Ekonomi Indonesia",
            "url": "https://www.antaranews.com/berita/999/ekonomi-indonesia",
            "snippet": "Headline depan singkat.",
            "source": "ANTARA",
            "is_direct_news": True,
            "is_deep_content": False,
        }]

    def fast_google_news(query, limit=3):
        return [{
            "title": "Berita Wrapper Google",
            "url": "https://news.google.com/rss/articles/wrapper",
            "snippet": "Wrapper only",
            "source": "Media X",
            "is_deep_content": False,
        }]

    def fake_scrape(url, query="", max_chars=2500):
        calls["scrape"] += 1
        if "example.go.id" in url:
            time.sleep(1.5)
            return "Slow content that should miss deadline"
        if "antaranews.com" in url:
            long_text = (
                "Isi lengkap berita ekonomi Indonesia menunjukkan pertumbuhan yang stabil sepanjang kuartal terakhir "
                "didukung konsumsi domestik dan investasi infrastruktur nasional yang terus meningkat."
            )
            article_cache.set(url, {
                "url": url,
                "content": long_text,
                "source_type": "web_article",
            })
            return long_text
        return ""

    monkeypatch.setattr(tool_helpers, "fetch_wikipedia_intro", slow_wiki)
    monkeypatch.setattr(tool_helpers, "_search_duckduckgo", fast_ddg)
    monkeypatch.setattr(tool_helpers, "fetch_direct_publisher_news", fast_direct_news)
    monkeypatch.setattr(tool_helpers, "fetch_google_news_rss", fast_google_news)
    monkeypatch.setattr(tool_helpers, "_scrape_page_content", fake_scrape)

    start = time.monotonic()
    res = tool_helpers._deep_web_search(
        "ekonomi Indonesia hari ini",
        max_results=5,
        read_content=True,
        provider_deadline_seconds=0.45,
        scrape_deadline_seconds=0.45,
    )
    elapsed = time.monotonic() - start
    assert res["success"] is True
    assert elapsed < 1.6  # Did not wait 1.5s for slow wiki or 1.5s for slow site

    top = res["results"][0]
    assert top["url"] == "https://www.antaranews.com/berita/999/ekonomi-indonesia"
    assert top["is_deep_content"] is True
    assert top["content_level"] == "article_excerpt"
    assert "pertumbuhan yang stabil" in top["snippet"]

    # Repeated query hits cache without invoking DuckDuckGo again
    res2 = tool_helpers._deep_web_search("ekonomi Indonesia hari ini", max_results=5, read_content=True)
    assert res2.get("cache_hit") is True
    assert calls["ddg"] == 1

    # Follow-up read_search_result reuses article_cache without calling scraper_service.scrape_url
    class Store:
        def list_chat_history(self, owner_id, **kwargs):
            return [{
                "owner_id": 1,
                "slot_number": 1,
                "source": "mcp_tool",
                "tool_name": "search_web",
                "request_id": "req-1",
                "response_payload": {"success": True, "results": res["results"]},
            }]

    scrape_mock = Mock()
    monkeypatch.setattr(scraper_service, "scrape_url", scrape_mock)
    detail = source_detail_service.read_search_result(Store(), 1, 1, 1, "req-1")
    assert detail["success"] is True
    assert detail.get("cache_hit") is True
    assert "pertumbuhan yang stabil" in detail["content"]
    scrape_mock.assert_not_called()
    assert len(search_cache) == 1
