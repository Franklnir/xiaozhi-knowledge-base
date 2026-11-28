import asyncio
import re

import pytest

from xiaozhi.mcp.context import mcp_request_id_ctx
from xiaozhi.mcp.server import _SearchToolRegistrar
from xiaozhi.services import mcp_service


class _CaptureServer:
    def __init__(self):
        self.registered = {}

    def tool(self):
        def register(fn):
            self.registered[fn.__name__] = fn
            return fn
        return register


def test_each_mcp_tool_call_has_its_own_request_id(caplog):
    caplog.set_level("INFO", logger="xiaozhi.mcp.server")
    server = _CaptureServer()
    registrar = _SearchToolRegistrar(server)
    observed = []

    @registrar.tool()
    def lookup_formula(topic: str):
        observed.append(mcp_request_id_ctx.get())
        return {"topic": topic}

    inherited = mcp_request_id_ctx.set("bridge-id")
    try:
        assert server.registered["lookup_formula"]("first") == {"topic": "first"}
        assert server.registered["lookup_formula"]("second") == {"topic": "second"}
        assert len(set(observed)) == 2
        assert all(re.fullmatch(r"req-[0-9a-f]{32}", value) for value in observed)
        assert all(any(value in record.message for record in caplog.records) for value in observed)
        assert mcp_request_id_ctx.get() == "bridge-id"
    finally:
        mcp_request_id_ctx.reset(inherited)


def test_blocking_mcp_tool_keeps_request_id_in_worker_thread():
    server = _CaptureServer()
    registrar = _SearchToolRegistrar(server)

    @registrar.tool()
    def search_web(query: str):
        return {"query": query, "request_id": mcp_request_id_ctx.get()}

    result = asyncio.run(server.registered["search_web"]("weather"))
    assert result["query"] == "weather"
    assert re.fullmatch(r"req-[0-9a-f]{32}", result["request_id"])


def test_mcp_history_and_error_log_use_call_request_id(caplog, monkeypatch):
    class _HistoryStore:
        def __init__(self):
            self.calls = []

        def add_chat_history(self, owner_id, **kwargs):
            self.calls.append((owner_id, kwargs))

    history = _HistoryStore()
    monkeypatch.setattr(mcp_service, "_store_ref", history)
    server = _CaptureServer()
    registrar = _SearchToolRegistrar(server)
    caplog.set_level("INFO", logger="xiaozhi.mcp.server")

    @registrar.tool()
    def lookup_formula(topic: str):
        response = {"message": topic}
        mcp_service.record_mcp_tool_history_to_store(1, "lookup_formula", topic, {}, response)
        return response

    @registrar.tool()
    def failing_tool():
        raise ValueError("expected failure")

    assert server.registered["lookup_formula"]("gravity") == {"message": "gravity"}
    stored_id = history.calls[0][1]["request_id"]
    assert re.fullmatch(r"req-[0-9a-f]{32}", stored_id)
    assert any(stored_id in record.message for record in caplog.records)

    with pytest.raises(ValueError, match="expected failure"):
        server.registered["failing_tool"]()
    errors = [record for record in caplog.records if "MCP tool failing_tool failed" in record.message]
    assert len(errors) == 1
    assert re.fullmatch(r"\[req-[0-9a-f]{32}\].*", errors[0].message)
    assert mcp_request_id_ctx.get() == ""
