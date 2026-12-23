"""Modular, lightweight web search helpers (bounded TTL cache, streaming fetch, parallel providers)."""

from xiaozhi.services.web_search.cache import (
    ARTICLE_CACHE_TTL_SECONDS,
    NEWS_CACHE_TTL_SECONDS,
    SEARCH_CACHE_TTL_SECONDS,
    TTLCache,
    article_cache,
    clear_web_search_caches,
    search_cache,
)
from xiaozhi.services.web_search.fetch import (
    DEFAULT_MAX_HTML_BYTES,
    extract_clean_article_text,
    fetch_bounded_html,
)
from xiaozhi.services.web_search.providers import (
    fetch_direct_publisher_news,
    fetch_google_news_rss,
    fetch_wikipedia_intro,
)

__all__ = [
    "ARTICLE_CACHE_TTL_SECONDS",
    "DEFAULT_MAX_HTML_BYTES",
    "NEWS_CACHE_TTL_SECONDS",
    "SEARCH_CACHE_TTL_SECONDS",
    "TTLCache",
    "article_cache",
    "clear_web_search_caches",
    "extract_clean_article_text",
    "fetch_bounded_html",
    "fetch_direct_publisher_news",
    "fetch_google_news_rss",
    "fetch_wikipedia_intro",
    "search_cache",
]
