from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from xiaozhi.mcp.core_tools import register_core_tools
from xiaozhi.services import external_info_service, translator_service


class _DummyMCP:
    def __init__(self):
        self.tools = {}

    def tool(self):
        def decorator(fn):
            self.tools[fn.__name__] = fn
            return fn

        return decorator


def test_core_material_tool_docstrings_restrict_general_questions():
    mcp = _DummyMCP()
    register_core_tools(mcp, store=MagicMock(), record_mcp_tool_history=MagicMock())

    search_doc = (mcp.tools["search_course_materials"].__doc__ or "").lower()
    api_doc = (mcp.tools["read_live_api_data"].__doc__ or "").lower()
    db_doc = (mcp.tools["read_material_database"].__doc__ or "").lower()

    assert "gunakan tool ini untuk pertanyaan umum." not in search_doc
    assert "jangan gunakan tool ini untuk pertanyaan umum" in search_doc
    assert "search_web" in search_doc

    assert "jangan gunakan" in api_doc
    assert "get_weather_bmkg" in api_doc

    assert "jangan gunakan" in db_doc
    assert "search_web" in db_doc


def test_translate_text_falls_back_to_mymemory_when_google_rate_limited(monkeypatch):
    calls = []

    def fake_get(url, params=None, timeout=None):
        calls.append((url, params, timeout))
        if "translate.googleapis.com" in url:
            return SimpleNamespace(status_code=429, json=lambda: {})
        if "mymemory.translated.net" in url:
            return SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "responseStatus": 200,
                    "responseData": {"translatedText": "Selamat sore semuanya"},
                },
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(translator_service, "HAS_REQUESTS", True)
    monkeypatch.setattr(translator_service.requests, "get", fake_get)

    res = translator_service.translate_text("Good afternoon everyone", target_lang="id", source_lang="en")
    assert res["success"] is True
    assert res["translated"] == "Selamat sore semuanya"
    assert res["provider"] == "mymemory"
    assert len(calls) == 2
    assert calls[1][2] == 5


def test_translate_text_does_not_suggest_pip_install_when_requests_is_installed(monkeypatch):
    def fake_get(url, params=None, timeout=None):
        return SimpleNamespace(status_code=503, json=lambda: {})

    monkeypatch.setattr(translator_service, "HAS_REQUESTS", True)
    monkeypatch.setattr(translator_service.requests, "get", fake_get)

    res = translator_service.translate_text("Good afternoon everyone", target_lang="id", source_lang="en")
    assert res["success"] is False
    assert "pip install requests" not in res["error"].lower()
    assert "gangguan" in res["error"].lower() or "batas" in res["error"].lower()


def test_translate_text_reports_missing_requests_only_when_unavailable(monkeypatch):
    monkeypatch.setattr(translator_service, "HAS_REQUESTS", False)

    res = translator_service.translate_text("Good afternoon everyone", target_lang="id", source_lang="en")
    assert res["success"] is False
    assert "requests" in res["error"].lower()


@pytest.mark.parametrize(
    ("raw_city", "expected_query_fragment", "expected_name"),
    [
        ("Kabupaten Lahat", "name=Lahat", "Lahat"),
        ("Jakarta Selatan", "name=Jakarta&", "Jakarta"),
        ("Jaktim", "name=Jakarta&", "Jakarta"),
        ("Biruen", "name=Bireuen", "Bireuen"),
        ("Lombok Tengah", "name=Praya", "Praya"),
        ("Bekasi Timur", "name=Bekasi&", "Bekasi"),
    ],
)
def test_get_weather_data_geocoding_cleanup_aliases_and_id_priority(
    monkeypatch, raw_city, expected_query_fragment, expected_name
):
    requested_urls = []

    def fake_get(url, headers=None, timeout=None):
        requested_urls.append(url)
        if "geocoding-api.open-meteo.com" in url:
            if expected_query_fragment in url:
                return SimpleNamespace(
                    status_code=200,
                    json=lambda: {
                        "results": [
                            {
                                "name": expected_name,
                                "latitude": -1.0,
                                "longitude": 100.0,
                                "admin1": "Other",
                                "country": "Otherland",
                                "country_code": "XX",
                            },
                            {
                                "name": expected_name,
                                "latitude": -6.2,
                                "longitude": 106.8,
                                "admin1": "Indonesia Region",
                                "country": "Indonesia",
                                "country_code": "ID",
                            },
                        ]
                    },
                )
            return SimpleNamespace(status_code=200, json=lambda: {})

        if "api.open-meteo.com/v1/forecast" in url:
            return SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "current_weather": {
                        "temperature": 29.5,
                        "windspeed": 10.2,
                        "winddirection": 180,
                        "weathercode": 2,
                    },
                    "daily": {
                        "temperature_2m_max": [32.0],
                        "temperature_2m_min": [24.0],
                    },
                },
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(external_info_service.requests, "get", fake_get)

    res = external_info_service.get_weather_data(raw_city)
    assert res["success"] is True
    assert expected_name in res["lokasi"]
    assert "Indonesia" in res["lokasi"]
    assert res["koordinat"] == {"latitude": -6.2, "longitude": 106.8}


def test_get_weather_data_falls_back_to_english_and_supports_foreign_city(monkeypatch):
    def fake_get(url, headers=None, timeout=None):
        if "geocoding-api.open-meteo.com" in url:
            if "language=id" in url:
                return SimpleNamespace(status_code=200, json=lambda: {})
            if "language=en" in url and "name=Tokyo" in url:
                return SimpleNamespace(
                    status_code=200,
                    json=lambda: {
                        "results": [
                            {
                                "name": "Tokyo",
                                "latitude": 35.68,
                                "longitude": 139.76,
                                "admin1": "Tokyo",
                                "country": "Japan",
                                "country_code": "JP",
                            }
                        ]
                    },
                )
            return SimpleNamespace(status_code=200, json=lambda: {})
        if "api.open-meteo.com/v1/forecast" in url:
            return SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "current_weather": {"temperature": 12.0, "windspeed": 5.0, "winddirection": 90, "weathercode": 0},
                    "daily": {"temperature_2m_max": [15.0], "temperature_2m_min": [7.0]},
                },
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(external_info_service.requests, "get", fake_get)

    res = external_info_service.get_weather_data("Tokyo")
    assert res["success"] is True
    assert "Tokyo" in res["lokasi"]
    assert "Japan" in res["lokasi"]
