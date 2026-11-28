"""Request identifiers shared by HTTP, WebSocket, and MCP entry points."""

import logging
import uuid

logger = logging.getLogger("xiaozhi.request_id")


def new_request_id() -> str:
    return f"req-{uuid.uuid4().hex}"


class WebSocketRequestIDMiddleware:
    """Give every WebSocket connection an ID without changing message payloads."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "websocket":
            await self.app(scope, receive, send)
            return

        request_id = new_request_id()
        scope.setdefault("state", {})["request_id"] = request_id
        path = scope.get("path", "")
        logger.info("[%s] WebSocket open path=%s", request_id, path)

        async def send_with_request_id(message):
            if message["type"] == "websocket.accept":
                message = dict(message)
                message["headers"] = [
                    *message.get("headers", []),
                    (b"x-request-id", request_id.encode("ascii")),
                ]
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            logger.exception("[%s] WebSocket failed path=%s", request_id, path)
            raise
        finally:
            logger.info("[%s] WebSocket closed path=%s", request_id, path)
