"""Assembles the FastAPI application."""

import os
import traceback
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tolmach.ai.orchestrator import ChatManager
from tolmach.api import rest, ws
from tolmach.config import FRONTEND_DIR, data_dir
from tolmach.pty.manager import SessionManager
from tolmach.security import Guard, GuardMiddleware
from tolmach.storage.db import Db


@dataclass
class Context:
    """Everything a request handler may need; lives in app.state.ctx."""

    guard: Guard
    data_dir: Path
    db: Db
    sessions: SessionManager
    chats: ChatManager


class HeadersMiddleware:
    """Content-Security-Policy: the page may load code only from this server, so
    even if model output slipped past sanitising it could not pull in a script."""

    def __init__(self, app: ASGIApp, port: int) -> None:
        self.app = app
        policy = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            f"connect-src 'self' ws://127.0.0.1:{port} ws://localhost:{port}; "
            "object-src 'none'; base-uri 'none'; form-action 'none'"
        )
        self.headers = [
            (b"content-security-policy", policy.encode()),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), *self.headers]
            await send(message)

        await self.app(scope, receive, send_with_headers)


def create_app(*, token: str, port: int) -> FastAPI:
    guard = Guard(token, port)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        base = data_dir()
        db = await Db.open(base / "app.db")
        sessions = SessionManager(db, base)
        chats = ChatManager(db, sessions)
        await sessions.startup()
        await chats.startup()
        app.state.ctx = Context(guard, base, db, sessions, chats)
        yield
        await chats.shutdown()
        await sessions.shutdown()
        await db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, error: Exception) -> JSONResponse:
        # Keep the traceback in a file the user can show us, and tell the window
        # what kind of error it was instead of a bare "500".
        log = data_dir() / "errors.log"
        with open(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as file:
            file.write(
                f"\n--- {datetime.now().isoformat(timespec='seconds')} "
                f"{request.method} {request.url.path}\n"
            )
            file.write("".join(traceback.format_exception(error)))
        detail = f"Internal error: {type(error).__name__}: {error}"[:300]
        return JSONResponse({"detail": f"{detail} (full text in {log})"}, status_code=500)

    app.add_middleware(HeadersMiddleware, port=port)
    app.add_middleware(GuardMiddleware, guard=guard)  # added last = runs first
    app.include_router(rest.router)
    app.include_router(ws.router)
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
    return app
