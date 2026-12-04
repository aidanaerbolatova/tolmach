"""The chat loop: model proposes -> the user decides -> we run -> model reads.

The one rule that never bends: a command reaches the terminal only after the
user clicked Run on it. The model cannot start anything by itself.
"""

import asyncio
import contextlib
import json
import os
from collections.abc import Callable
from typing import Any

import keyring
from pydantic import BaseModel, ValidationError

from tolmach.ai import runner
from tolmach.ai.base import Done, Message, Provider, ProviderError, TextDelta, ToolResult
from tolmach.ai.context import blocks_context, compose_user_text
from tolmach.ai.prompts import PROPOSE_COMMAND, system_prompt
from tolmach.ai.redaction import redact
from tolmach.ai.risk import final_risk, needs_confirmation
from tolmach.config import KEYRING_SERVICE
from tolmach.pty.manager import SessionManager
from tolmach.shell.ansi import truncate_middle
from tolmach.storage.db import Db, new_id, now

HISTORY_CHAR_LIMIT = 400_000


class Part(BaseModel):
    token: str
    meaning: str


class Proposal(BaseModel):
    """Validated input of the propose_command tool."""

    command: str
    summary: str = ""
    parts: list[Part] = []
    risk: str = "modifies"
    expect: str = ""


async def get_key(name: str) -> str | None:
    return await asyncio.to_thread(keyring.get_password, KEYRING_SERVICE, name)


async def make_provider(name: str) -> Provider | None:
    """Builds the configured provider, or None if its key is missing."""
    if os.environ.get("TOLMACH_FAKE_AI"):
        from tolmach.ai.fake_provider import FakeProvider

        return FakeProvider()
    key = await get_key(name)
    if not key:
        return None
    if name == "gemini":
        from tolmach.ai.gemini_provider import GeminiProvider

        return GeminiProvider(key)
    from tolmach.ai.anthropic_provider import AnthropicProvider

    return AnthropicProvider(key)


class Chat:
    def __init__(self, chats: "ChatManager", session_id: str) -> None:
        self.chats = chats
        self.db = chats.db
        self.session_id = session_id
        self.emit: Callable[[dict[str, Any]], None] = lambda event: None
        self.history: list[Message] | None = None
        self.task: asyncio.Task | None = None
        self.decisions: dict[str, asyncio.Future] = {}
        self.queued: tuple[str, list[str]] | None = None
        self.last_request: dict[str, Any] | None = None
        self.context_seq = -1  # last block already shown to the model

    # --- entry points ------------------------------------------------------

    async def user_message(self, text: str, attachments: list[str]) -> None:
        if self.task and not self.task.done():
            # Mid-turn: open cards are answered "rejected" and the message is
            # delivered as soon as the loop reaches a safe point.
            self.queued = (text, attachments)
            self._resolve_all({"action": "reject", "comment": "The user sent a new message."})
            return
        await self._load()
        await self._append_user(text, attachments)
        self.task = asyncio.create_task(self._guarded_turn())

    def decide(self, proposal_id: str, decision: dict[str, Any]) -> None:
        future = self.decisions.get(proposal_id)
        if future and not future.done():
            future.set_result(decision)

    def stop(self) -> None:
        if self.task and not self.task.done():
            self.task.cancel()

    # --- history -----------------------------------------------------------

    async def _load(self) -> None:
        if self.history is not None:
            return
        self.history = []
        rows = await self.db.all(
            "SELECT content FROM messages WHERE session_id = ? ORDER BY seq", (self.session_id,)
        )
        for row in rows:
            data = json.loads(row["content"])
            self.history.append(Message.from_json(data["message"]))
            self.context_seq = max(self.context_seq, data.get("context_seq", -1))
        await self._repair()

    async def _repair(self) -> None:
        """An assistant turn with tool calls must be followed by their results,
        or the provider rejects the history. Fill in what an interruption left."""
        assert self.history is not None
        if self.history and self.history[-1].role == "assistant" and self.history[-1].tool_calls:
            results = [
                ToolResult(c.id, c.name, {"status": "rejected", "comment": "Interrupted."})
                for c in self.history[-1].tool_calls
            ]
            await self._save(Message("tool", tool_results=results))
            await self.db.run(
                "UPDATE proposals SET status = 'rejected' "
                "WHERE session_id = ? AND status IN ('pending', 'running')",
                (self.session_id,),
            )

    async def _save(self, message: Message, **extra: Any) -> str:
        assert self.history is not None
        self.history.append(message)
        message_id = new_id()
        meta = {k: extra.pop(k) for k in ("display", "context_seq") if k in extra}
        await self.db.insert(
            "messages",
            {
                "id": message_id,
                "session_id": self.session_id,
                "seq": len(self.history),
                "role": message.role,
                "content": json.dumps({"message": message.to_json(), **meta}, ensure_ascii=False),
                "created_at": now(),
                **extra,
            },
        )
        return message_id

    async def _append_user(self, text: str, attachments: list[str]) -> None:
        settings = await self.db.settings()
        patterns = settings["redaction_patterns"]
        live = self.chats.sessions.live.get(self.session_id)
        blocks = await self.db.all(
            "SELECT seq, command, exit_code, output_text FROM blocks "
            "WHERE session_id = ? AND seq > ? AND fullscreen = 0 ORDER BY seq DESC LIMIT 10",
            (self.session_id, self.context_seq),
        )
        blocks.reverse()
        if blocks:
            self.context_seq = blocks[-1]["seq"]
        screen = ""
        if live and (live.tracker.current is not None or not live.tracker.integrated):
            # No block boundaries here (inside ssh, or no integration): show the screen.
            screen = "\n".join(live.tail_text(8192).split("\n")[-40:]).strip()
        composed = compose_user_text(
            text,
            cwd=live.tracker.cwd if live else None,
            blocks_text=redact(blocks_context(blocks, settings["context_chars"]), patterns),
            screen_text=redact(screen, patterns),
            attachments=[redact(a, patterns) for a in attachments],
        )
        message_id = await self._save(
            Message("user", text=composed), display=text, context_seq=self.context_seq
        )
        await self.db.index("message", message_id, self.session_id, text)

    # --- the turn loop -----------------------------------------------------

    async def _guarded_turn(self) -> None:
        try:
            await self._turn()
        except asyncio.CancelledError:
            self._resolve_all(None)
            with contextlib.suppress(Exception):  # the session may already be deleted
                await self._repair()
            self.emit({"type": "stopped"})
        except Exception as error:  # a chat failure must never take the terminal down
            with contextlib.suppress(Exception):
                await self._repair()
            self.emit({"type": "error", "kind": "internal", "message": str(error)})
        finally:
            self.emit({"type": "done"})

    async def _turn(self) -> None:
        assert self.history is not None
        while True:
            settings = await self.db.settings()
            host = await self._host()
            if host["ai_policy"] == "off":
                self.emit(
                    {"type": "error", "kind": "config", "message": "AI is off for this host."}
                )
                return
            provider = await make_provider(settings["provider"])
            if provider is None:
                self.emit(
                    {
                        "type": "error",
                        "kind": "config",
                        "message": f"No API key for {settings['provider']}. Add one in Settings.",
                    }
                )
                return
            model = settings.get(f"{provider.name}_model", "") or "fake-1"
            system = system_prompt(language=settings["ai_language"], host=host)
            messages = _fit(self.history)
            self.last_request = {
                "provider": provider.name,
                "model": model,
                "system": system,
                "messages": [m.to_json() | {"raw": None} for m in messages],
            }

            self.emit({"type": "assistant_start"})
            done: Done | None = None
            async for event in provider.stream(
                model=model, system=system, messages=messages, tools=[PROPOSE_COMMAND]
            ):
                if isinstance(event, TextDelta):
                    self.emit({"type": "text_delta", "text": event.text})
                elif isinstance(event, ProviderError):
                    self.emit(
                        {
                            "type": "error",
                            "kind": event.kind,
                            "message": event.message,
                            "retryable": event.retryable,
                        }
                    )
                    return
                else:
                    done = event
            if done is None:
                return

            price = settings["prices"].get(model, [0, 0])
            cost = (
                done.usage.input_tokens * price[0] + done.usage.output_tokens * price[1]
            ) / 1_000_000
            message_id = await self._save(
                done.message,
                provider=provider.name,
                model=model,
                input_tokens=done.usage.input_tokens,
                output_tokens=done.usage.output_tokens,
                cost_usd=cost,
            )
            await self.db.index("message", message_id, self.session_id, done.message.text)
            self.emit({"type": "usage", **(await self.usage())})
            if done.stop_reason == "refusal":
                self.emit({"type": "error", "kind": "refusal", "message": done.detail})
                return

            if done.message.tool_calls:
                results = await self._handle_calls(message_id, done.message, host, settings)
                await self._save(Message("tool", tool_results=results))
            if self.queued:
                text, attachments = self.queued
                self.queued = None
                await self._append_user(text, attachments)
                self.emit({"type": "user_delivered"})
                continue
            if not done.message.tool_calls:
                return

    async def _handle_calls(
        self, message_id: str, message: Message, host: dict, settings: dict
    ) -> list[ToolResult]:
        results: dict[str, ToolResult] = {}
        proposals: list[tuple[str, Proposal]] = []
        for call in message.tool_calls:
            try:
                if call.name != PROPOSE_COMMAND.name:
                    raise ValueError(f"unknown tool {call.name}")
                proposal = Proposal.model_validate(call.input)
            except (ValidationError, ValueError) as error:
                results[call.id] = ToolResult(
                    call.id, call.name, {"status": "error", "message": str(error)[:500]}
                )
                continue
            risk = final_risk(proposal.risk, proposal.command)
            await self.db.insert(
                "proposals",
                {
                    "id": call.id,
                    "session_id": self.session_id,
                    "message_id": message_id,
                    "command": proposal.command,
                    "payload": proposal.model_dump_json(),
                    "risk_model": proposal.risk,
                    "risk_final": risk,
                    "status": "pending",
                },
            )
            self.decisions[call.id] = asyncio.get_running_loop().create_future()
            self.emit(
                {
                    "type": "proposal",
                    "proposal": proposal.model_dump() | {"id": call.id, "risk": risk},
                }
            )
            proposals.append((call.id, proposal))

        # One at a time, in the order proposed: two commands must never be
        # typed into the same terminal at once.
        for call_id, proposal in proposals:
            content = await self._resolve(call_id, proposal, host, settings)
            results[call_id] = ToolResult(call_id, PROPOSE_COMMAND.name, content)
        return [results[c.id] for c in message.tool_calls]

    async def _resolve(
        self, call_id: str, proposal: Proposal, host: dict, settings: dict
    ) -> dict[str, Any]:
        while True:
            decision = await self._decision(call_id)
            if decision is None or decision.get("action") != "run":
                comment = (decision or {}).get("comment") or ""
                await self._status(call_id, "rejected")
                return {"status": "rejected", "comment": comment}

            command = (decision.get("command") or proposal.command).strip()
            risk = final_risk(proposal.risk, command)
            if needs_confirmation(risk, host.get("env_label")) and not decision.get("confirmed"):
                await self._status(call_id, "pending", needs="confirm", risk=risk, command=command)
                continue
            live = self.chats.sessions.live.get(self.session_id)
            problem = runner.precheck(live, force=bool(decision.get("force")))
            if problem or live is None:
                await self._status(call_id, "pending", needs="force", reason=problem)
                continue

            await self._status(call_id, "running", command=command)
            result = await runner.run_command(
                live,
                command,
                timeout=float(settings["command_timeout"]),
                on_timeout=lambda: self._ask_timeout(call_id),
            )
            output, truncated = truncate_middle(
                redact(result.output, settings["redaction_patterns"]), settings["result_chars"]
            )
            if host["ai_policy"] == "ask":
                # The user sees exactly what would be sent and may withhold it.
                await self._status(call_id, "running", needs="send", preview=output)
                answer = await self._decision(call_id)
                if answer is None or answer.get("action") != "send":
                    output, truncated = "(the user chose not to share the output)", False
            await self.db.update("proposals", call_id, {"block_id": result.block_id})
            await self._status(call_id, result.status, exit_code=result.exit_code)
            content: dict[str, Any] = {
                "status": result.status,
                "exit_code": result.exit_code,
                "output": output,
                "truncated": truncated,
                "duration_ms": result.duration_ms,
            }
            if command != proposal.command:
                content["note"] = f"The user edited the command and ran: {command}"
            return content

    async def _decision(self, call_id: str) -> dict[str, Any] | None:
        result = await self.decisions[call_id]
        self.decisions[call_id] = asyncio.get_running_loop().create_future()
        return result

    async def _ask_timeout(self, call_id: str) -> str:
        await self._status(call_id, "running", needs="timeout")
        answer = await self._decision(call_id)
        return (answer or {}).get("action") or "send"

    async def _status(self, call_id: str, status: str, **extra: Any) -> None:
        await self.db.update("proposals", call_id, {"status": status})
        self.emit({"type": "proposal_status", "proposal_id": call_id, "status": status, **extra})

    def _resolve_all(self, decision: dict[str, Any] | None) -> None:
        for future in self.decisions.values():
            if not future.done():
                future.set_result(decision)

    async def _host(self) -> dict:
        host = await self.db.one(
            "SELECT h.* FROM hosts h JOIN sessions s ON s.host_id = h.id WHERE s.id = ?",
            (self.session_id,),
        )
        if host is None:
            raise KeyError(self.session_id)
        return host

    async def usage(self) -> dict[str, Any]:
        row = await self.db.one(
            "SELECT COALESCE(SUM(input_tokens), 0) AS input_tokens, "
            "COALESCE(SUM(output_tokens), 0) AS output_tokens, "
            "COALESCE(SUM(cost_usd), 0) AS cost_usd FROM messages WHERE session_id = ?",
            (self.session_id,),
        )
        return row or {}


def _fit(history: list[Message]) -> list[Message]:
    """If the conversation got too long, drop old command outputs (newest kept)."""
    total = sum(len(m.text) + sum(len(str(r.content)) for r in m.tool_results) for m in history)
    if total <= HISTORY_CHAR_LIMIT:
        return history
    fitted: list[Message] = []
    excess = total - HISTORY_CHAR_LIMIT
    for message in history[:-4]:
        if excess > 0 and message.role == "tool":
            trimmed = []
            for r in message.tool_results:
                excess -= len(str(r.content.get("output", "")))
                trimmed.append(
                    ToolResult(r.call_id, r.name, r.content | {"output": "(output omitted)"})
                )
            message = Message("tool", tool_results=trimmed)
        fitted.append(message)
    return fitted + history[-4:]


class ChatManager:
    def __init__(self, db: Db, sessions: SessionManager) -> None:
        self.db = db
        self.sessions = sessions
        self.chats: dict[str, Chat] = {}
        sessions.on_session_end.append(self._session_ended)

    async def startup(self) -> None:
        await self.db.run(
            "UPDATE proposals SET status = 'rejected' WHERE status IN ('pending', 'running')"
        )

    def get(self, session_id: str) -> Chat:
        if session_id not in self.chats:
            self.chats[session_id] = Chat(self, session_id)
        return self.chats[session_id]

    def _session_ended(self, session_id: str) -> None:
        chat = self.chats.get(session_id)
        if chat:
            chat.stop()

    async def shutdown(self) -> None:
        for chat in self.chats.values():
            chat.stop()
            if chat.task:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await chat.task
