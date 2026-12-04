"""WebSocket endpoints: the terminal byte stream and the chat event stream."""

import asyncio
import contextlib
import json
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

router = APIRouter()


async def _authorized(ws: WebSocket) -> bool:
    if ws.app.state.ctx.guard.websocket_ok(ws):
        await ws.accept()
        return True
    await ws.close(code=4403)  # before accept this becomes an HTTP 403
    return False


@router.websocket("/ws/terminal/{session_id}")
async def terminal(ws: WebSocket, session_id: str) -> None:
    """Binary frames carry raw terminal bytes; text frames carry JSON control."""
    if not await _authorized(ws):
        return
    live = ws.app.state.ctx.sessions.live.get(session_id)
    if live is None:
        await ws.send_json({"type": "exit", "code": None})
        await ws.close()
        return
    try:
        from_offset = int(ws.query_params.get("from", "0"))
    except ValueError:
        from_offset = 0
    queue, start = live.attach(from_offset)
    await ws.send_json(
        {
            "type": "attached",
            "offset": start,
            "integrated": live.tracker.integrated,
            "cwd": live.tracker.cwd,
        }
    )

    async def pump() -> None:
        while True:
            item = await queue.get()
            if item is None:  # another window took over this session
                await ws.close(code=4000)
                return
            if isinstance(item, bytes):
                await ws.send_bytes(item)
            else:
                await ws.send_json(item)
                if item["type"] == "exit":
                    await ws.close()
                    return

    sender = asyncio.create_task(pump())
    try:
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                break
            if message.get("bytes") is not None:
                live.user_input(message["bytes"])
            elif message.get("text"):
                control = json.loads(message["text"])
                if control.get("type") == "resize":
                    live.resize(int(control["cols"]), int(control["rows"]))
                elif control.get("type") == "ack":
                    live.ack(int(control["bytes"]))
    except (WebSocketDisconnect, RuntimeError, ValueError, KeyError):
        pass
    finally:
        live.detach(queue)
        sender.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await sender


@router.websocket("/ws/chat/{session_id}")
async def chat(ws: WebSocket, session_id: str) -> None:
    if not await _authorized(ws):
        return
    c = ws.app.state.ctx
    conversation = c.chats.get(session_id)
    queue: asyncio.Queue = asyncio.Queue()
    emit = queue.put_nowait
    conversation.emit = emit

    async def pump() -> None:
        while True:
            await ws.send_json(await queue.get())

    sender = asyncio.create_task(pump())
    try:
        while True:
            data: dict[str, Any] = await ws.receive_json()
            kind = data.get("type")
            if kind == "user_message":
                attachments = await _attachments(c, data.get("attachments") or [])
                await conversation.user_message(str(data.get("text", "")), attachments)
            elif kind == "decide":
                conversation.decide(str(data.get("proposal_id")), data.get("decision") or {})
            elif kind == "stop":
                conversation.stop()
    except (WebSocketDisconnect, RuntimeError, ValueError):
        pass
    finally:
        if conversation.emit is emit:
            conversation.emit = lambda event: None
        sender.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await sender


async def _attachments(c: Any, items: list[dict]) -> list[str]:
    texts = []
    for item in items[:5]:
        if item.get("kind") == "block":
            block = await c.db.one(
                "SELECT command, exit_code, output_text FROM blocks WHERE id = ?",
                (item.get("block_id"),),
            )
            if block:
                output = (block["output_text"] or "")[:8000]
                texts.append(f"$ {block['command']}  [exit {block['exit_code']}]\n{output}")
        elif item.get("text"):
            texts.append(str(item["text"])[:8000])
    return texts
