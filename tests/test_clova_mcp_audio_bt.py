from unittest.mock import MagicMock

from xiaozhi.mcp import clova_tools
from xiaozhi.mcp.context import mcp_active_owner_ctx


class _DummyMCP:
    def __init__(self):
        self.tools = {}

    def tool(self):
        def decorator(fn):
            self.tools[fn.__name__] = fn
            return fn

        return decorator


def test_clova_device_stop_pause_resume_and_bluetooth(monkeypatch):
    sent = []

    def fake_send(owner_id, payload, request_id=""):
        sent.append((owner_id, payload))
        return {"success": True}

    monkeypatch.setattr(clova_tools, "_gateway_send_clova_payload", fake_send)

    mcp = _DummyMCP()
    clova_tools.register_clova_tools(mcp, store=MagicMock(), record_mcp_tool_history=MagicMock())
    tool = mcp.tools["clova_device"]

    tok = mcp_active_owner_ctx.set(42)
    try:
        r_stop = tool(action="stop")
        assert r_stop["success"] is True
        assert r_stop["action"] == "audio_stop"

        r_pause = tool(action="pause")
        assert r_pause["success"] is True
        assert r_pause["action"] == "audio_pause"

        r_resume = tool(action="resume")
        assert r_resume["success"] is True
        assert r_resume["action"] == "audio_resume"

        r_bt_on = tool(action="bluetooth_on")
        assert r_bt_on["success"] is True
        assert r_bt_on["bluetooth_active"] is True

        r_bt_off = tool(action="bluetooth_off")
        assert r_bt_off["success"] is True
        assert r_bt_off["bluetooth_active"] is False
    finally:
        mcp_active_owner_ctx.reset(tok)

    assert sent == [
        (42, {"action": "audio_stop", "wait_ack": False}),
        (42, {"action": "audio_pause", "wait_ack": False}),
        (42, {"action": "audio_resume", "wait_ack": False}),
        (42, {"action": "set_bluetooth", "enabled": True, "wait_ack": True}),
        (42, {"action": "set_bluetooth", "enabled": False, "wait_ack": True}),
    ]


def test_try_stop_clova_playback_never_touches_esp32(monkeypatch):
    sent = []
    monkeypatch.setattr(
        clova_tools,
        "is_clova_playback_target",
        lambda owner_id, active_mac=None: (active_mac or "").upper() == "AA:BB:CC:DD:EE:01",
    )
    monkeypatch.setattr(
        clova_tools,
        "_gateway_send_clova_payload",
        lambda owner_id, payload, request_id="": sent.append((owner_id, payload)) or {"success": True},
    )

    # ESP32 MAC -> must return False and NOT call Clova gateway
    assert clova_tools.try_stop_clova_playback(42, active_mac="11:22:33:44:55:66") is False
    assert sent == []

    # Clova MAC -> stops Clova via audio_stop
    assert clova_tools.try_stop_clova_playback(42, active_mac="AA:BB:CC:DD:EE:01") is True
    assert sent == [(42, {"action": "audio_stop", "wait_ack": False})]
