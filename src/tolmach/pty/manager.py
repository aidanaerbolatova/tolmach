"""Live terminal sessions.

A session's PTY belongs to the backend, not to the browser tab. The window can
reload or crash and reconnect later: it asks for the log from the offset it
already has and then follows the live stream.
"""

import asyncio
import os
import re
import secrets
import shlex
from datetime import datetime
from pathlib import Path
from typing import Any

from tolmach.config import (
    FLOW_HIGH,
    FLOW_LOW,
    INTEGRATION_DIR,
    LOG_LIMIT_BYTES,
    REPLAY_BYTES,
)
from tolmach.pty.process import PtyProcess
from tolmach.shell.ansi import to_plain_text
from tolmach.shell.blocks import Block, BlockTracker
from tolmach.shell.osc import OscScanner
from tolmach.storage.db import Db, new_id, now
from tolmach.storage.logs import SessionLog, log_path

SSH_TARGET = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@:-]*")
OUTPUT_TEXT_LIMIT = 200_000


def ssh_command(host: dict) -> str:
    """The command line typed into the shell to connect to an SSH host."""
    parts = ["ssh"]
    if host.get("identity_file"):
        # IdentitiesOnly: offer this key only, not every key the agent holds.
        parts += ["-i", shlex.quote(host["identity_file"]), "-o", "IdentitiesOnly=yes"]
    if host.get("port"):
        parts += ["-p", str(int(host["port"]))]
    return " ".join([*parts, host["ssh_target"]])


def valid_ssh_target(target: str) -> bool:
    """The target is typed into a shell, so allow host-name characters only."""
    return bool(SSH_TARGET.fullmatch(target))


class LiveSession:
    def __init__(self, manager: "SessionManager", row: dict, host: dict, settings: dict) -> None:
        self.manager = manager
        self.id: str = row["id"]
        self.host = host
        self.record = bool(row["record"])
        self.cols: int = row["cols"]
        self.rows: int = row["rows"]
        self.log = SessionLog(log_path(manager.data_dir, self.id), LOG_LIMIT_BYTES)
        self.scanner = OscScanner()
        self.nonce = secrets.token_hex(8)
        self.tracker = BlockTracker(
            self.id, self.nonce, row.get("next_seq", 0), self._block_started, self._block_ended
        )
        self.tracker.cwd = row.get("last_cwd")
        self.queue: asyncio.Queue | None = None
        self.unacked = 0
        self.last_output_at = 0.0
        self.block_waiters: list[asyncio.Future] = []
        self._loop = asyncio.get_running_loop()
        self._initial_command: str | None = None
        self._scan_base = self.log.size  # scanner offsets start at 0 for this run
        # Used to drop empty sessions: `fresh` means created in this run (not
        # resumed); `typed` means the user pressed Enter outside a password prompt.
        self.fresh = False
        self.typed = False

        shell = os.environ.get("SHELL", "/bin/zsh")
        env = _child_env()
        if settings["shell_integration"] and shell.endswith("zsh"):
            env["TOLMACH_USER_ZDOTDIR"] = env.get("ZDOTDIR", str(Path.home()))
            env["ZDOTDIR"] = str(INTEGRATION_DIR)
            env["TOLMACH_NONCE"] = self.nonce

        cwd = str(Path.home())
        if host["kind"] == "ssh":
            self._initial_command = ssh_command(host)
            # Fallback if the prompt marker never arrives (integration disabled).
            self._loop.call_later(1.5, self._send_initial)
        elif row.get("last_cwd") and os.path.isdir(row["last_cwd"]):
            cwd = row["last_cwd"]

        self.pty = PtyProcess(
            executable=shell,
            argv=["-" + os.path.basename(shell)],  # leading dash = login shell
            env=env,
            cwd=cwd,
            cols=self.cols,
            rows=self.rows,
            on_output=self._output,
            on_exit=self._exited,
        )

    # --- PTY callbacks -----------------------------------------------------

    def _output(self, data: bytes) -> None:
        self.last_output_at = self._loop.time()
        base = self.log.size  # absolute offset of data[0]
        self.log.append(data)
        cwd_before = self.tracker.cwd
        sent = 0
        for marker in self.scanner.feed(data):
            marker.start += self._scan_base
            marker.end += self._scan_base
            # Forward the bytes up to the marker first, so the client receives
            # "block started/ended" at the exact place in the stream.
            cut = min(max(marker.end - base, sent), len(data))
            if cut > sent:
                self._send(data[sent:cut])
                sent = cut
            self.tracker.handle(marker)
            if marker.kind == "A":
                self._send_initial()
        if sent < len(data):
            self._send(data[sent:])
        if self.tracker.cwd != cwd_before:
            self.emit({"type": "cwd", "path": self.tracker.cwd})

    def _send_initial(self) -> None:
        if self._initial_command and not self.pty.exited:
            self.pty.write(self._initial_command.encode() + b"\r")
        self._initial_command = None

    def user_input(self, data: bytes) -> None:
        """Keys from the user. Enter at a password prompt (echo off, line mode)
        does not count as using the session: ssh asks for one before you are in."""
        if b"\r" in data and not self.pty.hidden_input():
            self.typed = True
        self.pty.write(data)

    def _exited(self, code: int) -> None:
        self.tracker.abort(self.log.size)
        self.emit({"type": "exit", "code": code})
        for waiter in self.block_waiters:
            if not waiter.done():
                waiter.set_result(None)
        self.block_waiters.clear()
        self._loop.create_task(self.manager._session_ended(self))

    # --- blocks ------------------------------------------------------------

    def _block_started(self, block: Block) -> None:
        self.emit({"type": "block_start", "block": _block_json(block)})

    def _block_ended(self, block: Block) -> None:
        raw = self.block_bytes(block)
        text = to_plain_text(raw)[:OUTPUT_TEXT_LIMIT]
        self.emit({"type": "block_end", "block": _block_json(block)})
        for waiter in self.block_waiters:
            if not waiter.done():
                waiter.set_result((block, text))
        self.block_waiters.clear()
        if self.record:
            self._loop.create_task(self.manager._save_block(block, text))

    def block_bytes(self, block: Block) -> bytes:
        end = block.log_end if block.log_end is not None else self.log.size
        if end - block.log_start <= 1_000_000:
            return self.log.read(block.log_start, end)
        half = 500_000
        return self.log.read(block.log_start, block.log_start + half) + self.log.read(
            end - half, end
        )

    def wait_block_end(self) -> asyncio.Future:
        waiter: asyncio.Future = self._loop.create_future()
        self.block_waiters.append(waiter)
        return waiter

    def tail_text(self, size: int = 4096) -> str:
        return to_plain_text(self.log.read(max(self.log.size - size, 0)))

    # --- client connection -------------------------------------------------

    def attach(self, from_offset: int) -> tuple[asyncio.Queue, int]:
        """Returns the event queue and the offset the replay starts from."""
        start = max(min(from_offset, self.log.size), self.log.size - REPLAY_BYTES, 0)
        backlog = self.log.read(start)
        # No await between reading the log and installing the queue, so no
        # output can slip through the gap.
        if self.queue is not None:
            self.queue.put_nowait(None)  # tells the previous client to go away
        self.queue = asyncio.Queue()
        self.unacked = 0
        self.pty.resume()
        if backlog:
            self.queue.put_nowait(backlog)
        return self.queue, start

    def detach(self, queue: asyncio.Queue) -> None:
        if self.queue is queue:
            self.queue = None
            self.unacked = 0
            self.pty.resume()

    def _send(self, data: bytes) -> None:
        if self.queue is None:
            return
        self.queue.put_nowait(data)
        self.unacked += len(data)
        if self.unacked > FLOW_HIGH:
            # The browser cannot keep up: stop reading, the kernel slows the child.
            self.pty.pause()

    def ack(self, count: int) -> None:
        self.unacked = max(self.unacked - count, 0)
        if self.unacked < FLOW_LOW:
            self.pty.resume()

    def emit(self, event: dict[str, Any]) -> None:
        if self.queue is not None:
            self.queue.put_nowait(event)

    def resize(self, cols: int, rows: int) -> None:
        if 2 <= cols <= 1000 and 2 <= rows <= 1000:
            self.cols, self.rows = cols, rows
            self.pty.resize(cols, rows)


class SessionManager:
    def __init__(self, db: Db, data_dir: Path) -> None:
        self.db = db
        self.data_dir = data_dir
        self.live: dict[str, LiveSession] = {}
        self.on_session_end: list = []  # callbacks(session_id)

    async def startup(self) -> None:
        """Sessions still marked live belong to a previous run that died."""
        await self.db.run("UPDATE sessions SET status = 'ended' WHERE status = 'live'")
        await self.db.run("DELETE FROM sessions WHERE record = 0")
        if not await self.db.one("SELECT id FROM hosts WHERE kind = 'local'"):
            await self.db.insert(
                "hosts",
                {"id": new_id(), "name": "Local", "kind": "local", "created_at": now()},
            )

    async def create(
        self, host_id: str, *, record: bool = True, cols: int = 80, rows: int = 24
    ) -> dict:
        host = await self._host(host_id)
        row = {
            "id": new_id(),
            "host_id": host_id,
            "title": f"{host['name']} · {datetime.now().strftime('%d %b %H:%M')}",
            "status": "live",
            "record": int(record),
            "cols": min(max(cols, 20), 500),
            "rows": min(max(rows, 5), 300),
            "created_at": now(),
            "last_active_at": now(),
        }
        await self.db.insert("sessions", row)
        started = await self._start(row["id"], host)
        self.live[row["id"]].fresh = True
        return started

    async def resume(self, session_id: str) -> dict:
        if session_id in self.live:
            return await self.row(session_id)
        row = await self.row(session_id)
        host = await self._host(row["host_id"])
        stamp = datetime.now().strftime("%d.%m.%Y %H:%M")
        path = log_path(self.data_dir, session_id)
        with open(path, "ab") as f:
            f.write(f"\r\n\x1b[2m— session resumed {stamp} —\x1b[0m\r\n".encode())
        await self.db.update("sessions", session_id, {"status": "live", "last_active_at": now()})
        return await self._start(session_id, host)

    async def _start(self, session_id: str, host: dict) -> dict:
        row = await self.row(session_id)
        seq = await self.db.one(
            "SELECT COALESCE(MAX(seq), -1) + 1 AS n FROM blocks WHERE session_id = ?",
            (session_id,),
        )
        row["next_seq"] = seq["n"] if seq else 0
        self.live[session_id] = LiveSession(self, row, host, await self.db.settings())
        return row

    async def row(self, session_id: str) -> dict:
        row = await self.db.one("SELECT * FROM sessions WHERE id = ?", (session_id,))
        if row is None:
            raise KeyError(session_id)
        return row

    async def _host(self, host_id: str) -> dict:
        host = await self.db.one("SELECT * FROM hosts WHERE id = ?", (host_id,))
        if host is None:
            raise KeyError(host_id)
        if host["kind"] == "ssh" and not valid_ssh_target(host["ssh_target"] or ""):
            raise ValueError("invalid ssh target")
        return host

    def close(self, session_id: str) -> None:
        session = self.live.get(session_id)
        if session:
            session.pty.terminate()

    async def _save_block(self, block: Block, text: str) -> None:
        await self.db.insert(
            "blocks",
            {
                "id": block.id,
                "session_id": block.session_id,
                "seq": block.seq,
                "command": block.command,
                "origin": block.origin,
                "detection": block.detection,
                "cwd": block.cwd,
                "exit_code": block.exit_code,
                "fullscreen": int(block.fullscreen),
                "log_start": block.log_start,
                "log_end": block.log_end,
                "output_text": "" if block.fullscreen else text,
                "started_at": block.started_at,
                "finished_at": block.finished_at,
            },
        )
        await self.db.index("command", block.id, block.session_id, block.command)
        if not block.fullscreen:
            await self.db.index("output", block.id, block.session_id, text)

    async def _session_ended(self, session: LiveSession) -> None:
        self.live.pop(session.id, None)
        session.log.close()
        for callback in self.on_session_end:
            callback(session.id)
        if not session.record:
            # Private session: leave nothing behind.
            await self.delete(session.id)
            return
        if await self._is_empty(session):
            # Opened and closed without doing anything: not worth a row in history.
            await self.delete(session.id)
            return
        await self.db.update(
            "sessions",
            session.id,
            {
                "status": "ended",
                "log_size": session.log.size,
                "last_cwd": session.tracker.cwd,
                "cols": session.cols,
                "rows": session.rows,
                "last_active_at": now(),
            },
        )

    async def _is_empty(self, session: LiveSession) -> bool:
        if not session.fresh or session.typed:
            return False
        row = await self.db.one(
            "SELECT pinned,"
            " (SELECT COUNT(*) FROM blocks WHERE session_id = s.id) AS blocks,"
            " (SELECT COUNT(*) FROM messages WHERE session_id = s.id) AS messages"
            " FROM sessions s WHERE id = ?",
            (session.id,),
        )
        return bool(row) and not row["pinned"] and not row["blocks"] and not row["messages"]

    async def delete(self, session_id: str) -> None:
        self.close(session_id)
        await self.db.delete_session(session_id)
        log_path(self.data_dir, session_id).unlink(missing_ok=True)

    async def shutdown(self) -> None:
        sessions = list(self.live.values())
        for session in sessions:
            session.pty.terminate()
        for _ in range(30):  # up to 3 s for the children to go
            if not self.live:
                break
            await asyncio.sleep(0.1)


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    # Do not leak our own virtualenv into the user's shell.
    venv = env.pop("VIRTUAL_ENV", None)
    if venv:
        parts = env.get("PATH", "").split(os.pathsep)
        env["PATH"] = os.pathsep.join(p for p in parts if not p.startswith(venv))
    for key in [k for k in env if k.startswith(("UV_", "TOLMACH_"))]:
        env.pop(key)
    env.update(TERM="xterm-256color", COLORTERM="truecolor", TERM_PROGRAM="Tolmach")
    env.setdefault("LANG", "en_US.UTF-8")
    return env


def _block_json(block: Block) -> dict[str, Any]:
    return {
        "id": block.id,
        "seq": block.seq,
        "command": block.command,
        "origin": block.origin,
        "exit_code": block.exit_code,
        "cwd": block.cwd,
    }
