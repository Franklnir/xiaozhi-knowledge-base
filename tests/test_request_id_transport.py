import re

from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient

from xiaozhi.core.request_id import WebSocketRequestIDMiddleware
from xiaozhi.main import app


def test_http_error_and_log_share_request_id(caplog):
    caplog.set_level("INFO")
    client = TestClient(app)
    first = client.get("/__request_id_probe__")
    second = client.get("/__request_id_probe__")

    first_id = first.headers["X-Request-ID"]
    second_id = second.headers["X-Request-ID"]
    assert first.status_code == second.status_code == 404
    assert re.fullmatch(r"req-[0-9a-f]{32}", first_id)
    assert first_id != second_id
    assert any(first_id in record.message and "status=404" in record.message for record in caplog.records)


def test_websocket_connection_has_request_id(caplog):
    websocket_app = FastAPI()
    websocket_app.add_middleware(WebSocketRequestIDMiddleware)

    @websocket_app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_text(websocket.state.request_id)
        await websocket.close()

    caplog.set_level("INFO", logger="xiaozhi.request_id")
    with TestClient(websocket_app).websocket_connect("/ws") as socket:
        request_id = socket.receive_text()
        assert re.fullmatch(r"req-[0-9a-f]{32}", request_id)

    assert any(request_id in record.message and "WebSocket open" in record.message for record in caplog.records)
    assert any(request_id in record.message and "WebSocket closed" in record.message for record in caplog.records)
