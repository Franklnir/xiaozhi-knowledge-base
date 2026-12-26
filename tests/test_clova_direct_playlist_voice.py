"""Tests for XiaoZhi voice repeat (1..10x), shuffle, and playlist opts in Clova Direct."""

from xiaozhi.mcp import clova_tools


def test_extract_repeat_count_indonesian_and_english_clamped():
    assert clova_tools.extract_repeat_count("snowfall") == 1
    assert clova_tools.extract_repeat_count("putar snowfall ulang 3 kali") == 3
    assert clova_tools.extract_repeat_count("snowfall repeat 5") == 5
    assert clova_tools.extract_repeat_count("lagu tulus 4x") == 4
    assert clova_tools.extract_repeat_count("putar snowfall ulangi 99 kali") == 10
    assert clova_tools.extract_repeat_count("putar snowfall ulang 0 kali") == 1


def test_apply_clova_playback_instructions_starts_direct_repeat_session(monkeypatch):
    sent_payloads = []
    monkeypatch.setattr(clova_tools, "is_clova_playback_target", lambda oid, active_mac=None: True)
    monkeypatch.setattr(
        clova_tools,
        "_gateway_send_clova_payload",
        lambda oid, payload: sent_payloads.append((oid, payload)) or {"success": True},
    )

    resp = {"success": True}
    out = clova_tools.apply_clova_playback_instructions(
        resp,
        9,
        "snowfall",
        video_id="LlN8MPS7KQs",
        duration="02:03",
        repeat_query="putar snowfall ulang 4 kali",
    )
    assert out["repeat_count"] == 4
    assert out["playback_source"] == "clova_direct"
    assert len(sent_payloads) == 1
    oid, payload = sent_payloads[0]
    assert oid == 9
    assert payload["action"] == "playlist_play"
    assert payload["repeat_count"] == 4
    assert payload["shuffle"] is False
    assert payload["tracks"][0]["video_id"] == "LlN8MPS7KQs"


def test_parse_clova_playlist_opts_handles_name_number_and_kv():
    assert clova_tools._parse_clova_playlist_opts("snowfall") == (0, "snowfall", False, 1)
    assert clova_tools._parse_clova_playlist_opts("3") == (3, "", False, 1)
    assert clova_tools._parse_clova_playlist_opts("query=tulus,repeat=5,shuffle=true") == (0, "tulus", True, 5)
    assert clova_tools._parse_clova_playlist_opts('{"track": 2, "repeat_count": 7, "shuffle": true}') == (2, "", True, 7)
