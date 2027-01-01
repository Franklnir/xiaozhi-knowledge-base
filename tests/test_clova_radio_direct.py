"""Tests for Clova Direct 25 Live Radio stations catalog, API routes, and /clova layout."""

from __future__ import annotations

import asyncio
import json
import urllib.error
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from xiaozhi.routers import clova as clova_router
from xiaozhi.services.clova_radio_service import (
    CLOVA_RADIO_STATIONS,
    get_clova_radio_station,
    list_clova_radio_stations,
)


class _FakeRequest:
    def __init__(self, body: dict | None = None) -> None:
        self._body = body or {}
        self.query_params = {}
        self.headers = {}
        self.state = SimpleNamespace(request_id="req-test-radio")

    async def json(self):
        return self._body


def test_curated_25_radio_stations_catalog_integrity():
    assert len(CLOVA_RADIO_STATIONS) == 25
    listed = list_clova_radio_stations()
    assert len(listed) == 25
    ids = {s["id"] for s in CLOVA_RADIO_STATIONS}
    urls = {s["stream_url"] for s in CLOVA_RADIO_STATIONS}
    assert len(ids) == 25
    assert len(urls) == 25
    assert all(s["id"].startswith("radio_") for s in CLOVA_RADIO_STATIONS)
    assert all(s["stream_url"].startswith(("https://", "http://")) for s in CLOVA_RADIO_STATIONS)
    assert sum(1 for s in CLOVA_RADIO_STATIONS if s["region"] == "ID") == 13
    assert sum(1 for s in CLOVA_RADIO_STATIONS if s["region"] == "INTL") == 12
    assert get_clova_radio_station("radio_prambors_smg")["name"] == "Prambors FM"
    assert get_clova_radio_station("radio_nonexistent") is None


def test_clova_radio_api_list_play_and_bluetooth_conflict(monkeypatch):
    monkeypatch.setattr(clova_router, "require_user", lambda req: {"id": 7, "username": "irsyad"})

    res_list = asyncio.run(clova_router.api_clova_radio_list(_FakeRequest()))
    assert res_list.status_code == 200
    body_list = json.loads(res_list.body)
    assert body_list["success"] is True
    assert body_list["count"] == 25
    assert len(body_list["stations"]) == 25

    res_404 = asyncio.run(clova_router.api_clova_radio_play(_FakeRequest({"station_id": "radio_unknown"})))
    assert res_404.status_code == 404

    sent = []
    monkeypatch.setattr(
        clova_router,
        "_gateway_send_clova_payload",
        lambda oid, payload, request_id="": sent.append((oid, payload)) or {"success": True, "mac": "C0:84:7D:00:C8:20", "transport": "ws"},
    )
    res_ok = asyncio.run(
        clova_router.api_clova_radio_play(
            _FakeRequest({"mac": "C0:84:7D:00:C8:20", "station_id": "radio_bbc_world"})
        )
    )
    assert res_ok.status_code == 200
    assert sent[0][0] == 7
    assert sent[0][1]["action"] == "radio_play"
    assert sent[0][1]["station_id"] == "radio_bbc_world"
    assert sent[0][1]["stream_url"].startswith("https://")

    # Simulate Gateway 409 Bluetooth conflict
    def _raise_bt_409(oid, payload, request_id=""):
        err_body = json.dumps({"success": False, "error": "Mode Bluetooth sedang aktif."}).encode("utf-8")
        raise urllib.error.HTTPError("http://gw", 409, "Conflict", {}, BytesIO(err_body))

    monkeypatch.setattr(clova_router, "_gateway_send_clova_payload", _raise_bt_409)
    res_bt = asyncio.run(
        clova_router.api_clova_radio_play(
            _FakeRequest({"mac": "C0:84:7D:00:C8:20", "station_id": "radio_prambors_smg"})
        )
    )
    assert res_bt.status_code == 409
    assert json.loads(res_bt.body)["bluetooth_active"] is True


def test_clova_template_places_radio_card_before_logs_and_ota():
    tpl = (Path(__file__).resolve().parents[1] / "templates" / "clova.html").read_text(encoding="utf-8")
    idx_tokens = tpl.index("id=\"mqttTokenList\"")
    idx_radio = tpl.index("id=\"clovaRadioCard\"")
    idx_logs = tpl.index("class=\"app-card clova-card-logs\"")
    idx_ota = tpl.index("class=\"app-card clova-card-ota\"")
    assert idx_tokens < idx_radio < idx_logs < idx_ota
    assert "clova-radio-grid-scroll" in tpl
    assert "onClovaRadioCardClick" in tpl
    assert "toggleClovaRadioPause" in tpl
