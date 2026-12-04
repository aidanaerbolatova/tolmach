"""REST API. Every route here is behind the token check in security.py."""

import asyncio
import json
from pathlib import Path
from typing import Any, Literal

import keyring
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from tolmach.ai.orchestrator import get_key, make_provider
from tolmach.config import ANTHROPIC_MODELS, DEFAULT_SETTINGS, KEYRING_SERVICE, REPLAY_BYTES
from tolmach.pty.manager import valid_ssh_target
from tolmach.ssh.config_import import read_ssh_hosts
from tolmach.storage.db import new_id, now
from tolmach.storage.logs import log_path, read_log

router = APIRouter(prefix="/api")
PROVIDERS = ("anthropic", "gemini")


class HostIn(BaseModel):
    name: str
    kind: Literal["local", "ssh"] = "ssh"
    ssh_target: str | None = None
    env_label: Literal["prod", "staging", "dev"] | None = None
    ai_policy: Literal["off", "ask", "auto"] | None = None
    notes: str | None = None
    identity_file: str | None = None
    port: int | None = None


class SessionIn(BaseModel):
    host_id: str
    record: bool = True
    cols: int = 80
    rows: int = 24


class SessionPatch(BaseModel):
    title: str | None = None
    pinned: bool | None = None
    archived: bool | None = None


class InputIn(BaseModel):
    text: str
    submit: bool = False


class SnippetIn(BaseModel):
    name: str
    template: str
    description: str | None = None
    host_id: str | None = None


class KeyIn(BaseModel):
    key: str


def ctx(request: Request) -> Any:
    return request.app.state.ctx


# --- bootstrap ---------------------------------------------------------------


@router.get("/bootstrap")
async def bootstrap(request: Request) -> dict:
    c = ctx(request)
    return {
        "hosts": await c.db.all("SELECT * FROM hosts ORDER BY kind, name"),
        "sessions": await _sessions(c),
        "settings": await c.db.settings(),
        "snippets": await c.db.all("SELECT * FROM snippets ORDER BY name"),
        "providers": await _providers(),
    }


async def _sessions(c: Any) -> list[dict]:
    return await c.db.all(
        "SELECT id, host_id, title, status, pinned, archived, record, last_active_at "
        "FROM sessions ORDER BY pinned DESC, last_active_at DESC"
    )


async def _providers() -> dict:
    return {
        "anthropic": {"has_key": bool(await get_key("anthropic")), "models": ANTHROPIC_MODELS},
        "gemini": {"has_key": bool(await get_key("gemini")), "models": []},
    }


# --- hosts -------------------------------------------------------------------


def _check_host(body: HostIn) -> dict:
    values = body.model_dump()
    if body.kind == "ssh":
        if not valid_ssh_target(body.ssh_target or ""):
            raise HTTPException(422, "ssh target may contain only letters, digits and . _ - @ :")
        values["identity_file"] = _key_path(body.identity_file)
        if body.port is not None and not 1 <= body.port <= 65535:
            raise HTTPException(422, "port must be between 1 and 65535")
    else:
        values.update(ssh_target=None, identity_file=None, port=None)
    # Production hosts ask before sending output unless told otherwise.
    values["ai_policy"] = body.ai_policy or ("ask" if body.env_label == "prod" else "auto")
    return values


def _key_path(raw: str | None) -> str | None:
    """Checks the private key path. We keep the path only and never read the key."""
    if not raw or not raw.strip():
        return None
    path = Path(raw.strip()).expanduser()
    if any(ord(c) < 32 for c in str(path)) or not path.is_file():
        raise HTTPException(422, f"key file not found: {path}")
    if path.suffix == ".pub":
        raise HTTPException(422, "that is the public key; choose the private one (no .pub)")
    return str(path)


@router.post("/hosts")
async def create_host(body: HostIn, request: Request) -> dict:
    values = _check_host(body) | {"id": new_id(), "created_at": now()}
    await ctx(request).db.insert("hosts", values)
    return values


@router.patch("/hosts/{host_id}")
async def update_host(host_id: str, body: HostIn, request: Request) -> dict:
    values = _check_host(body)
    values.pop("kind")  # a host never changes its kind
    await ctx(request).db.update("hosts", host_id, values)
    return {"ok": True}


@router.delete("/hosts/{host_id}")
async def delete_host(host_id: str, request: Request) -> dict:
    c = ctx(request)
    host = await c.db.one("SELECT kind FROM hosts WHERE id = ?", (host_id,))
    if not host or host["kind"] == "local":
        raise HTTPException(400, "this host cannot be deleted")
    for row in await c.db.all("SELECT id FROM sessions WHERE host_id = ?", (host_id,)):
        await c.sessions.delete(row["id"])
    await c.db.run("DELETE FROM hosts WHERE id = ?", (host_id,))
    return {"ok": True}


@router.get("/ssh-config")
async def ssh_config(request: Request) -> list[dict]:
    known = {h["ssh_target"] for h in await ctx(request).db.all("SELECT ssh_target FROM hosts")}
    hosts = await asyncio.to_thread(read_ssh_hosts)
    return [h | {"known": h["alias"] in known} for h in hosts if valid_ssh_target(h["alias"])]


# --- sessions ----------------------------------------------------------------


@router.get("/sessions")
async def list_sessions(request: Request) -> list[dict]:
    return await _sessions(ctx(request))


@router.post("/sessions")
async def create_session(body: SessionIn, request: Request) -> dict:
    try:
        return await ctx(request).sessions.create(
            body.host_id, record=body.record, cols=body.cols, rows=body.rows
        )
    except (KeyError, ValueError) as error:
        raise HTTPException(400, str(error)) from error


@router.get("/sessions/{session_id}")
async def get_session(session_id: str, request: Request) -> dict:
    c = ctx(request)
    try:
        row = await c.sessions.row(session_id)
    except KeyError as error:
        raise HTTPException(404, "no such session") from error
    live = c.sessions.live.get(session_id)
    if live:
        row["last_cwd"] = live.tracker.cwd
    return row


@router.patch("/sessions/{session_id}")
async def patch_session(session_id: str, body: SessionPatch, request: Request) -> dict:
    values = {k: v for k, v in body.model_dump().items() if v is not None}
    await ctx(request).db.update(
        "sessions",
        session_id,
        {k: (int(v) if isinstance(v, bool) else v) for k, v in values.items()},
    )
    return {"ok": True}


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str, request: Request) -> dict:
    await ctx(request).sessions.delete(session_id)
    return {"ok": True}


@router.post("/sessions/{session_id}/resume")
async def resume_session(session_id: str, request: Request) -> dict:
    try:
        return await ctx(request).sessions.resume(session_id)
    except (KeyError, ValueError) as error:
        raise HTTPException(400, str(error)) from error


@router.post("/sessions/{session_id}/close")
async def close_session(session_id: str, request: Request) -> dict:
    ctx(request).sessions.close(session_id)
    return {"ok": True}


@router.get("/sessions/{session_id}/log")
async def session_log(session_id: str, request: Request) -> Response:
    """The tail of the raw log, for replaying an ended session."""
    c = ctx(request)
    path = log_path(c.data_dir, session_id)
    size = path.stat().st_size if path.exists() else 0
    start = max(size - REPLAY_BYTES, 0)
    data = await asyncio.to_thread(read_log, path, start, size)
    return Response(
        data, media_type="application/octet-stream", headers={"X-Log-Start": str(start)}
    )


@router.get("/sessions/{session_id}/blocks")
async def session_blocks(session_id: str, request: Request) -> list[dict]:
    return await ctx(request).db.all(
        "SELECT id, seq, command, origin, exit_code, cwd, started_at FROM blocks "
        "WHERE session_id = ? ORDER BY seq",
        (session_id,),
    )


@router.get("/blocks/{block_id}")
async def get_block(block_id: str, request: Request) -> dict:
    block = await ctx(request).db.one("SELECT * FROM blocks WHERE id = ?", (block_id,))
    if not block:
        raise HTTPException(404, "the block is not saved yet")
    return block


@router.post("/sessions/{session_id}/input")
async def session_input(session_id: str, body: InputIn, request: Request) -> dict:
    live = ctx(request).sessions.live.get(session_id)
    if not live:
        raise HTTPException(409, "the session is not running")
    data = body.text.encode()
    if "\n" in body.text:
        data = b"\x1b[200~" + data + b"\x1b[201~"
    live.user_input(data + (b"\r" if body.submit else b""))
    return {"ok": True}


@router.get("/sessions/{session_id}/messages")
async def session_messages(session_id: str, request: Request) -> dict:
    c = ctx(request)
    rows = await c.db.all(
        "SELECT id, role, content FROM messages WHERE session_id = ? ORDER BY seq", (session_id,)
    )
    proposals = await c.db.all("SELECT * FROM proposals WHERE session_id = ?", (session_id,))
    by_message: dict[str, list[dict]] = {}
    for p in proposals:
        card = json.loads(p["payload"]) | {
            "id": p["id"],
            "risk": p["risk_final"],
            "status": p["status"],
        }
        by_message.setdefault(p["message_id"], []).append(card)
    messages = []
    for row in rows:
        data = json.loads(row["content"])
        if row["role"] == "user":
            messages.append({"role": "user", "text": data.get("display", "")})
        elif row["role"] == "assistant":
            messages.append(
                {
                    "role": "assistant",
                    "text": data["message"]["text"],
                    "proposals": by_message.get(row["id"], []),
                }
            )
    chat = c.chats.get(session_id)
    return {
        "messages": messages,
        "busy": bool(chat.task and not chat.task.done()),
        "usage": await chat.usage(),
    }


@router.get("/sessions/{session_id}/last-request")
async def last_request(session_id: str, request: Request) -> dict:
    return ctx(request).chats.get(session_id).last_request or {}


# --- search, snippets, settings ---------------------------------------------


@router.get("/search")
async def search(q: str, request: Request) -> list[dict]:
    return await ctx(request).db.search(q)


@router.post("/snippets")
async def create_snippet(body: SnippetIn, request: Request) -> dict:
    values = body.model_dump() | {"id": new_id(), "created_at": now()}
    await ctx(request).db.insert("snippets", values)
    return values


@router.delete("/snippets/{snippet_id}")
async def delete_snippet(snippet_id: str, request: Request) -> dict:
    await ctx(request).db.run("DELETE FROM snippets WHERE id = ?", (snippet_id,))
    return {"ok": True}


@router.patch("/settings")
async def patch_settings(body: dict[str, Any], request: Request) -> dict:
    c = ctx(request)
    for key, value in body.items():
        default = DEFAULT_SETTINGS.get(key)
        if default is None or (type(value) is not type(default) and not isinstance(default, float)):
            raise HTTPException(422, f"bad setting: {key}")
    await c.db.set_settings(body)
    return await c.db.settings()


# --- providers and keys ------------------------------------------------------


@router.get("/providers")
async def providers() -> dict:
    return await _providers()


@router.get("/providers/gemini/models")
async def gemini_models() -> list[dict]:
    provider = await make_provider("gemini")
    if provider is None:
        return []
    try:
        return await provider.list_models()
    except Exception as error:  # surfaced to the settings dialog
        raise HTTPException(502, f"could not list models: {error}") from error


@router.put("/providers/{name}/key")
async def set_key(name: str, body: KeyIn) -> dict:
    if name not in PROVIDERS or not body.key.strip():
        raise HTTPException(422, "unknown provider or empty key")
    # The key goes to the macOS Keychain and is never sent back to the page.
    await asyncio.to_thread(keyring.set_password, KEYRING_SERVICE, name, body.key.strip())
    return {"ok": True}


@router.delete("/providers/{name}/key")
async def delete_key(name: str) -> dict:
    if name not in PROVIDERS:
        raise HTTPException(422, "unknown provider")
    try:
        await asyncio.to_thread(keyring.delete_password, KEYRING_SERVICE, name)
    except keyring.errors.PasswordDeleteError:
        pass
    return {"ok": True}
