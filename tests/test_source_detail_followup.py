import base64
import json
from unittest.mock import Mock

from xiaozhi.mcp import web_tools
from xiaozhi.mcp.context import mcp_active_owner_ctx, mcp_active_slot_ctx, mcp_request_id_ctx
from xiaozhi.services import news_service, repo_search_service, source_detail_service
from xiaozhi.services import scraper_service


def row(tool, results, request_id="req-first", owner=7, slot=2):
    return {"owner_id": owner, "slot_number": slot, "source": "mcp_tool",
            "tool_name": tool, "request_id": request_id,
            "response_payload": json.dumps({"success": True, "results": results})}


class HistoryStore:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def list_chat_history(self, owner_id, **kwargs):
        self.calls.append((owner_id, kwargs))
        return self.rows


def test_search_results_are_numbered_with_trace_id():
    token = mcp_request_id_ctx.set("req-123")
    try:
        result = web_tools._mark_search_response({"results": [{"title": "A"}, {"title": "B"}]})
    finally:
        mcp_request_id_ctx.reset(token)
    assert [item["number"] for item in result["results"]] == [1, 2]
    assert result["search_request_id"] == "req-123"


def test_followup_uses_exact_search_and_same_account_slot(monkeypatch):
    latest = row("search_news", [{"title": "Wrong", "url": "https://example.org/wrong"}], "req-new")
    selected = row("search_news", [
        {"title": "First", "url": "https://example.org/first"},
        {"title": "Second", "url": "https://example.org/second"},
    ], "req-old")
    store = HistoryStore([row("search_news", [{"url": "https://example.org/other"}], owner=8),
                          row("search_news", [{"url": "https://example.org/slot"}], slot=1), latest, selected])
    scrape = Mock(return_value={"success": True, "title": "Second", "url": "https://example.org/second",
                                "content": "Article text", "source_type": "web_article"})
    monkeypatch.setattr(scraper_service, "scrape_url", scrape)
    result = source_detail_service.read_search_result(store, 7, 2, 2, "req-old")
    assert result["content"] == "Article text"
    assert result["search_request_id"] == "req-old"
    assert scrape.call_args.args[0] == "https://example.org/second"
    assert store.calls == [(7, {"limit": 60, "slot_number": 2, "strict_slot": True})]
    assert source_detail_service.read_search_result(store, 7, 2, 1, "req-missing")["status"] == "search_not_found"


def test_github_detail_uses_readme_api_not_web_scraper(monkeypatch):
    store = HistoryStore([row("search_github_repositories", [
        {"title": "maker/project", "url": "https://github.com/maker/project"}])])
    readme = Mock(return_value={"success": True, "status": "ok", "url": "https://github.com/maker/project",
                                "readme_excerpt": "# Project\nSetup", "content_level": "readme_excerpt"})
    scrape = Mock()
    monkeypatch.setattr(repo_search_service, "read_public_repository", readme)
    monkeypatch.setattr(scraper_service, "scrape_url", scrape)
    result = source_detail_service.read_search_result(store, 7, 2)
    assert result["content"] == "# Project\nSetup"
    readme.assert_called_once()
    scrape.assert_not_called()


def test_kompas_detail_resolves_publisher_url(monkeypatch):
    store = HistoryStore([row("search_news", [
        {"title": "Artikel Kompas - Kompas.com", "source": "Kompas.com",
         "url": "https://news.google.com/rss/articles/example"}])])
    direct = "https://money.kompas.com/read/2026/12/01/070000126/article"
    monkeypatch.setattr(news_service, "resolve_kompas_article_url", lambda _: direct)
    scrape = Mock(return_value={"success": True, "url": direct, "title": "Artikel Kompas",
                                "content": "Isi artikel", "source_type": "web_article"})
    monkeypatch.setattr(scraper_service, "scrape_url", scrape)
    result = source_detail_service.read_search_result(store, 7, 2)
    assert result["url"] == direct
    assert result["index_url"].startswith("https://news.google.com/")
    assert result["content"] == "Isi artikel"
    scrape.assert_called_once_with(direct, max_length=6000)


def test_unresolved_news_stays_headline_only(monkeypatch):
    store = HistoryStore([row("search_news", [
        {"title": "Headline", "source": "Other News", "snippet": "Feed excerpt",
         "url": "https://news.google.com/rss/articles/example"}])])
    scrape = Mock()
    monkeypatch.setattr(scraper_service, "scrape_url", scrape)
    result = source_detail_service.read_search_result(store, 7, 2)
    assert result["status"] == "headline_only"
    assert result["snippet"] == "Feed excerpt"
    scrape.assert_not_called()


def test_youtube_detail_reads_transcript_and_reports_missing_subtitle(monkeypatch):
    store = HistoryStore([row("search_youtube_news", [
        {"title": "News video", "url": "https://www.youtube.com/watch?v=aaaaaaaaaaa"}])])
    monkeypatch.setattr(scraper_service, "scrape_url", lambda *_args, **_kwargs: {
        "success": True, "content": "[00:10] News transcript", "source_type": "youtube_transcript"})
    result = source_detail_service.read_search_result(store, 7, 2)
    assert result["content_level"] == "youtube_transcript"
    assert "News transcript" in result["content"]
    monkeypatch.setattr(scraper_service, "scrape_url", lambda *_args, **_kwargs: {
        "success": False, "error": "Subtitle tidak tersedia"})
    assert source_detail_service.read_search_result(store, 7, 2)["status"] == "source_unavailable"


def test_kompas_resolver_accepts_only_matching_publisher_article(monkeypatch):
    html = (b'<a href="https://money.kompas.com/read/2026/12/01/070000126/article">'
            b'WIKA Beton Gunakan Teknologi Digital untuk Produksi Bantalan Rel Whoosh dan MRT Money</a>'
            b'<a href="https://kompas.com.evil.test/read/2026/12/01/070000126/article">'
            b'WIKA Beton Gunakan Teknologi Digital untuk Produksi Bantalan Rel Whoosh dan MRT</a>')
    fetch = Mock(return_value=(html, None))
    monkeypatch.setattr(news_service, "_fetch", fetch)
    url = news_service.resolve_kompas_article_url(
        "WIKA Beton Gunakan Teknologi Digital untuk Produksi Bantalan Rel Whoosh dan MRT - Kompas.com")
    assert url.startswith("https://money.kompas.com/read/")
    assert fetch.call_args.args[0] == "https://search.kompas.com/search"


def test_repository_reader_decodes_public_readme_and_rejects_bad_url(monkeypatch):
    metadata = Mock(status_code=200)
    metadata.json.return_value = {"full_name": "maker/project", "html_url": "https://github.com/maker/project",
                                  "private": False, "description": "Example"}
    readme = Mock(status_code=200)
    readme.json.return_value = {"encoding": "base64", "size": 15,
                                "content": base64.b64encode(b"# Safe README\n").decode(),
                                "html_url": "https://github.com/maker/project/blob/main/README.md"}
    request = Mock(side_effect=[metadata, readme])
    monkeypatch.setattr(repo_search_service.requests, "get", request)
    assert repo_search_service.read_public_repository("https://github.com/../bad")["status"] == "invalid_repo_url"
    result = repo_search_service.read_public_repository("https://github.com/maker/project")
    assert result["readme_excerpt"] == "# Safe README\n"
    assert result["content_level"] == "readme_excerpt"
    assert request.call_count == 2


def test_sqlite_history_followup_keeps_account_and_slot_isolation(tmp_path, monkeypatch):
    from xiaozhi.database.sqlite_store import SQLiteStore

    store = SQLiteStore(db_path=str(tmp_path / "search.db"))
    owner = store.create_user("reader", "password123")["id"]
    other = store.create_user("other", "password123")["id"]
    for user_id, slot, request_id, url in (
        (other, 2, "req-other", "https://example.org/other"),
        (owner, 1, "req-slot-one", "https://example.org/slot-one"),
        (owner, 2, "req-own", "https://example.org/own"),
    ):
        store.add_chat_history(user_id, source="mcp_tool", tool_name="search_news",
                               response_payload={"success": True, "results": [{"title": "Article", "url": url}]},
                               slot_number=slot, request_id=request_id)
    scrape = Mock(return_value={"success": True, "content": "Own article", "source_type": "web_article"})
    monkeypatch.setattr(scraper_service, "scrape_url", scrape)
    result = source_detail_service.read_search_result(store, owner, 2, search_request_id="req-own")
    assert result["content"] == "Own article"
    assert scrape.call_args.args[0] == "https://example.org/own"
    assert source_detail_service.read_search_result(store, owner, 2, search_request_id="req-slot-one")["status"] == "search_not_found"
    assert source_detail_service.read_search_result(store, owner, 2, search_request_id="req-other")["status"] == "search_not_found"


def test_mcp_search_then_followup_keeps_source_and_request_ids(tmp_path, monkeypatch):
    from xiaozhi.database.sqlite_store import SQLiteStore

    class Registrar:
        def __init__(self):
            self.tools = {}

        def tool(self):
            def register(fn):
                self.tools[fn.__name__] = fn
                return fn
            return register

    store = SQLiteStore(db_path=str(tmp_path / "followup.db"))
    owner = store.create_user("reader", "password123")["id"]
    mcp = Registrar()

    def record(owner_id, name, query, arguments, response):
        store.add_chat_history(owner_id, source="mcp_tool", tool_name=name, user_message=query,
                               request_payload=arguments, response_payload=response,
                               slot_number=mcp_active_slot_ctx.get(), request_id=mcp_request_id_ctx.get())

    web_tools.register_web_tools(mcp, store, record, lambda **_: {})
    monkeypatch.setattr(news_service, "search_latest_news", lambda *_args: {
        "success": True, "results": [{"title": "Public article", "url": "https://example.org/article"}]})
    monkeypatch.setattr(scraper_service, "scrape_url", lambda *_args, **_kwargs: {
        "success": True, "content": "Verified detail", "source_type": "web_article"})
    owner_token = mcp_active_owner_ctx.set(owner)
    slot_token = mcp_active_slot_ctx.set(2)
    search_token = mcp_request_id_ctx.set("req-search")
    try:
        found = mcp.tools["search_news"]("topic")
        assert found["search_request_id"] == "req-search"
        assert found["results"][0]["number"] == 1
        mcp_request_id_ctx.set("req-detail")
        detail = mcp.tools["read_search_result"](1, "req-search")
        assert detail["content"] == "Verified detail"
        assert detail["request_id"] == "req-detail"
        assert detail["search_request_id"] == "req-search"
    finally:
        mcp_request_id_ctx.reset(search_token)
        mcp_active_slot_ctx.reset(slot_token)
        mcp_active_owner_ctx.reset(owner_token)
