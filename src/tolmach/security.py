"""Access control for the local server.

A local server that spawns shells is remote code execution for anyone who can
reach it. Three checks close that door:

* Host header  - defeats DNS rebinding (a hostile domain resolving to 127.0.0.1).
* Origin header - defeats cross-site WebSocket hijacking (any web page can open
  ws://127.0.0.1:port, but the browser honestly reports where the page came from).
* Launch token - a random secret only our own window knows.
"""

import secrets

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket

TOKEN_HEADER = "x-tolmach-token"


def new_token() -> str:
    return secrets.token_urlsafe(32)


class Guard:
    def __init__(self, token: str, port: int) -> None:
        self.token = token
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.origins = {f"http://{h}" for h in self.hosts}

    def host_ok(self, headers: Headers) -> bool:
        return headers.get("host", "") in self.hosts

    def origin_ok(self, headers: Headers, *, required: bool) -> bool:
        origin = headers.get("origin")
        if origin is None:
            return not required
        return origin in self.origins

    def token_ok(self, candidate: str | None) -> bool:
        return candidate is not None and secrets.compare_digest(candidate, self.token)

    def websocket_ok(self, ws: WebSocket) -> bool:
        """Browsers always send Origin on WebSocket handshakes, so require it."""
        return (
            self.host_ok(ws.headers)
            and self.origin_ok(ws.headers, required=True)
            and self.token_ok(ws.query_params.get("token"))
        )


class GuardMiddleware:
    """Applies the Host check to everything and the token check to /api/*."""

    def __init__(self, app: ASGIApp, guard: Guard) -> None:
        self.app = app
        self.guard = guard

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            # WebSockets are checked in their handlers (they need to close with a code).
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if not self.guard.host_ok(headers):
            await _deny(scope, receive, send, "bad_host")
            return
        if scope["path"].startswith("/api/"):
            if not self.guard.origin_ok(headers, required=False):
                await _deny(scope, receive, send, "bad_origin")
                return
            if not self.guard.token_ok(headers.get(TOKEN_HEADER)):
                await _deny(scope, receive, send, "bad_token")
                return
        await self.app(scope, receive, send)


async def _deny(scope: Scope, receive: Receive, send: Send, code: str) -> None:
    response = JSONResponse({"error": {"code": code, "message": "forbidden"}}, status_code=403)
    await response(scope, receive, send)
