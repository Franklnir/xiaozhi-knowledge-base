"""Tests for distinct 6-preset Clova alarms and Direct-only YouTube playlist alarms."""

from __future__ import annotations

import array
import asyncio
import hashlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from xiaozhi.database.clova_alarms import (
    SQLiteClovaAlarmMixin,
    normalize_alarm_slot_input,
)
from xiaozhi.routers import clova as clova_router
from xiaozhi.services.clova_alarm_service import (
    CLOVA_ALARM_PRESETS,
    synthesize_alarm_pcm,
)


class _DummySQLiteAlarmStore(SQLiteClovaAlarmMixin):
    def __init__(self) -> None:
        self._conn = sqlite3.connect(":memory:")
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
        self._conn.execute("INSERT INTO users (id) VALUES (1)")
        self._init_clova_alarms()

    def _get_conn(self) -> sqlite3.Connection:
        return self._conn


class _FakeRequest:
    def __init__(self, body: dict | None = None, query_params: dict | None = None) -> None:
        self._body = body or {}
        self.query_params = query_params or {}
        self.headers = {}
        self.state = SimpleNamespace(request_id="req-test-alarm")

    async def json(self):
        return self._body


def test_six_alarm_presets_are_acoustically_distinct():
    pcm_hashes = set()
    zcr_profiles = {}
    for preset in CLOVA_ALARM_PRESETS:
        pid = preset["id"]
        pcm = synthesize_alarm_pcm(pid, sample_rate=8000)
        assert len(pcm) > 16000
        pcm_hashes.add(hashlib.sha256(pcm).hexdigest())
        samples = array.array("h")
        samples.frombytes(pcm)
        # Take left channel zero-crossing rate as a simple timbre/frequency signature
        left = samples[0::2]
        crossings = sum(1 for i in range(1, len(left)) if (left[i - 1] < 0) != (left[i] < 0))
        zcr_profiles[pid] = crossings / max(1, len(left))

    assert len(pcm_hashes) == 6
    assert len(set(round(v, 4) for v in zcr_profiles.values())) == 6
    # Piezo digital beep (2.52 kHz) and mechanical bell must have higher ZCR than deep mosque gong
    assert zcr_profiles["digital_beep"] > zcr_profiles["mosque_chime"]
    assert zcr_profiles["classic_bell"] > zcr_profiles["mosque_chime"]


def test_normalize_and_persist_playlist_direct_alarm_slot():
    norm = normalize_alarm_slot_input(
        1,
        enabled=True,
        label="Bangun Musik",
        days=["mon", "fri"],
        time_hhmm="06:30",
        preset_id="morning_chime",
        sound_source="playlist",
        playlist_video_id="LlN8MPS7KQs",
        playlist_title="Snowfall Relaxing",
        duration_sec=120,
    )
    assert norm["sound_source"] == "playlist"
    assert norm["playlist_video_id"] == "LlN8MPS7KQs"
    assert norm["playlist_title"] == "Snowfall Relaxing"
    assert norm["preset_id"] == "morning_chime"

    with pytest.raises(ValueError, match="TikTok/Radio"):
        normalize_alarm_slot_input(
            2,
            enabled=True,
            days=["mon"],
            time_hhmm="07:00",
            sound_source="playlist",
            playlist_video_id="tt_12345678",
        )

    store = _DummySQLiteAlarmStore()
    saved = store.save_clova_alarm_slot(
        1,
        1,
        {
            "enabled": True,
            "label": "Alarm Playlist",
            "days": ["mon", "wed"],
            "time_hhmm": "06:45",
            "preset_id": "doorbell_dingdong",
            "sound_source": "playlist",
            "playlist_video_id": "LlN8MPS7KQs",
            "playlist_title": "Snowfall Relaxing",
            "duration_sec": 90,
        },
        mac="C0:84:7D:00:C8:20",
    )
    slot1 = saved[0]
    assert slot1["sound_source"] == "playlist"
    assert slot1["playlist_video_id"] == "LlN8MPS7KQs"
    assert slot1["playlist_title"] == "Snowfall Relaxing"
    assert slot1["preset_id"] == "doorbell_dingdong"


def test_alarm_playlist_requires_clova_direct_mode_on_save_and_play(monkeypatch):
    store = _DummySQLiteAlarmStore()
    monkeypatch.setattr(clova_router, "require_user", lambda req: {"id": 1, "username": "irsyad"})
    monkeypatch.setattr(clova_router, "get_store", lambda: store)
    monkeypatch.setattr(
        clova_router,
        "_load_clova_direct_playlist_tracks",
        lambda owner_id, store=None: [
            {
                "track_id": 10,
                "track_number": 1,
                "video_id": "LlN8MPS7KQs",
                "title": "Snowfall Direct",
                "duration": "02:03",
            }
        ],
    )

    # Mode = server -> MUST reject with 409 requires_direct_mode=True
    monkeypatch.setattr(
        clova_router,
        "_gateway_get_clova_status",
        lambda owner_id, request_id="": {
            "devices": [{"mac": "C0:84:7D:00:C8:20", "audio_mode": "server", "online": True}]
        },
    )
    res_save_srv = asyncio.run(
        clova_router.api_clova_alarm_save(
            1,
            _FakeRequest(
                {
                    "mac": "C0:84:7D:00:C8:20",
                    "enabled": True,
                    "label": "Pagi",
                    "days": ["mon"],
                    "time_hhmm": "07:00",
                    "preset_id": "classic_bell",
                    "sound_source": "playlist",
                    "playlist_video_id": "LlN8MPS7KQs",
                    "duration_sec": 60,
                }
            ),
        )
    )
    assert res_save_srv.status_code == 409
    body_save_srv = json.loads(res_save_srv.body)
    assert body_save_srv["requires_direct_mode"] is True

    res_play_srv = asyncio.run(
        clova_router.api_clova_alarm_play(
            _FakeRequest(
                {
                    "mac": "C0:84:7D:00:C8:20",
                    "sound_source": "playlist",
                    "playlist_video_id": "LlN8MPS7KQs",
                }
            )
        )
    )
    assert res_play_srv.status_code == 409
    assert json.loads(res_play_srv.body)["requires_direct_mode"] is True

    # Mode = clova (Direct) -> MUST succeed and sync/dispatch
    monkeypatch.setattr(
        clova_router,
        "_gateway_get_clova_status",
        lambda owner_id, request_id="": {
            "devices": [{"mac": "C0:84:7D:00:C8:20", "audio_mode": "clova", "online": True}]
        },
    )
    synced_calls = []
    monkeypatch.setattr(
        clova_router,
        "_gateway_sync_clova_alarms",
        lambda oid, alarms, mac="", request_id="": synced_calls.append(alarms) or {"synced_devices": 1},
    )
    dispatched = []
    monkeypatch.setattr(
        clova_router,
        "_gateway_send_clova_payload",
        lambda oid, payload, request_id="": dispatched.append(payload) or {"success": True, "mac": "C0:84:7D:00:C8:20", "transport": "ws"},
    )

    res_save_ok = asyncio.run(
        clova_router.api_clova_alarm_save(
            1,
            _FakeRequest(
                {
                    "mac": "C0:84:7D:00:C8:20",
                    "enabled": True,
                    "label": "Pagi Direct",
                    "days": ["mon"],
                    "time_hhmm": "07:00",
                    "preset_id": "morning_chime",
                    "sound_source": "playlist",
                    "playlist_video_id": "LlN8MPS7KQs",
                    "duration_sec": 60,
                }
            ),
        )
    )
    assert res_save_ok.status_code == 200
    body_save_ok = json.loads(res_save_ok.body)
    assert body_save_ok["success"] is True
    assert body_save_ok["alarms"][0]["sound_source"] == "playlist"
    assert body_save_ok["alarms"][0]["playlist_title"] == "Snowfall Direct"
    assert len(synced_calls) == 1

    res_play_ok = asyncio.run(
        clova_router.api_clova_alarm_play(
            _FakeRequest(
                {
                    "mac": "C0:84:7D:00:C8:20",
                    "sound_source": "playlist",
                    "preset": "morning_chime",
                    "playlist_video_id": "LlN8MPS7KQs",
                    "duration_sec": 25,
                }
            )
        )
    )
    assert res_play_ok.status_code == 200
    assert dispatched[0]["action"] == "alarm_play"
    assert dispatched[0]["sound_source"] == "playlist"
    assert dispatched[0]["video_id"] == "LlN8MPS7KQs"


def test_clova_template_contains_direct_mode_overlay_and_playlist_picker():
    tpl = (Path(__file__).resolve().parents[1] / "templates" / "clova.html").read_text(encoding="utf-8")
    assert 'id="clovaAlarmDirectOverlay"' in tpl
    assert "switchToClovaDirectFromAlarmOverlay" in tpl
    assert "selectAlarmSoundSource('playlist')" in tpl
    assert 'id="alarmEditPlaylistList"' in tpl
    assert "Hanya Mendukung Via Clova (Direct)" in tpl
