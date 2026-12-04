"""Runs an approved command in a live session and collects its output."""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from tolmach.pty.manager import LiveSession
from tolmach.shell.ansi import to_plain_text

PROMPT_END = re.compile(r"[$#%>❯➜»]\s*$")


@dataclass
class RunResult:
    status: str  # completed | timeout | interrupted
    output: str
    exit_code: int | None
    duration_ms: int
    block_id: str | None


def precheck(live: LiveSession | None, *, force: bool = False) -> str | None:
    """Returns a reason not to type into the terminal right now, or None."""
    if live is None or live.pty.exited:
        return "The session is not running. Press Resume first."
    tracker = live.tracker
    if tracker.alt_screen:
        return "A full-screen program (vim, less, htop…) is open in the terminal."
    if live.pty.hidden_input():
        return "The terminal is waiting for hidden input, probably a password."
    if tracker.heuristic is not None:
        return "Another command from the assistant is still running."
    if force:
        return None
    if _integrated_prompt(live):
        return None
    if tracker.integrated and tracker.current is None:
        return "The shell is busy."
    # No markers here (inside ssh, or integration is off): judge by the last line.
    if not PROMPT_END.search(_last_line(live.tail_text(2048))):
        return "The terminal does not seem to be at a prompt; something may be running."
    return None


async def run_command(
    live: LiveSession,
    command: str,
    *,
    timeout: float,
    on_timeout: Callable[[], Awaitable[str]],
) -> RunResult:
    """`on_timeout` asks the user what to do and returns wait | send | interrupt."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    payload = command.encode()
    if "\n" in command:
        # Bracketed paste: the shell treats the lines as one pasted unit.
        payload = b"\x1b[200~" + payload + b"\x1b[201~"

    if _integrated_prompt(live):
        return await _run_with_markers(live, payload, started, timeout, on_timeout)
    return await _run_heuristic(live, command, payload, started, timeout, on_timeout)


def _integrated_prompt(live: LiveSession) -> bool:
    tracker = live.tracker
    return tracker.integrated and tracker.at_prompt and tracker.current is None


async def _run_with_markers(live, payload, started, timeout, on_timeout) -> RunResult:
    """Local zsh with integration: it reports the exact end and the exit code."""
    loop = asyncio.get_running_loop()
    start_offset = live.log.size
    live.tracker.next_origin = "ai"
    waiter = live.wait_block_end()
    live.pty.write(payload + b"\r")
    status = "completed"
    while True:
        try:
            result = await asyncio.wait_for(asyncio.shield(waiter), timeout)
            break
        except TimeoutError:
            action = await on_timeout()
            if action == "wait":
                continue
            status = "timeout"
            if action == "interrupt":
                status = "interrupted"
                live.pty.write(b"\x03")
                try:
                    result = await asyncio.wait_for(asyncio.shield(waiter), 3)
                    break
                except TimeoutError:
                    pass
            result = None
            break
    duration = int((loop.time() - started) * 1000)
    if result is None:  # still running, or the shell died
        block = live.tracker.current
        begin = block.log_start if block else start_offset
        text = to_plain_text(live.log.read(begin))
        if status == "completed":
            status = "interrupted"
        return RunResult(status, text.strip(), None, duration, block.id if block else None)
    block, text = result
    if block.fullscreen:
        text = "(the command opened a full-screen program; its screen was not captured)"
    return RunResult(status, text.strip(), block.exit_code, duration, block.id)


async def _run_heuristic(live, command, payload, started, timeout, on_timeout) -> RunResult:
    """No markers (e.g. inside ssh): guess the end by the prompt coming back."""
    loop = asyncio.get_running_loop()
    prompt = _last_line(live.tail_text(2048))
    prompt_known = bool(PROMPT_END.search(prompt))
    start = live.log.size
    block = live.tracker.start_heuristic(command, start)
    live.pty.write(payload + b"\r")
    status = "completed"
    deadline = started + timeout
    while True:
        await asyncio.sleep(0.1)
        if live.pty.exited:
            status = "interrupted"
            break
        idle = loop.time() - live.last_output_at
        if live.log.size > start:
            last = _last_line(to_plain_text(live.log.read(max(start, live.log.size - 2048))))
            if prompt_known and idle >= 0.3 and _same_prompt(prompt, last, command):
                break
            if not prompt_known and idle >= 2.0:
                break
        if loop.time() > deadline:
            action = await on_timeout()
            if action == "wait":
                deadline = loop.time() + timeout
                continue
            status = "timeout"
            if action == "interrupt":
                status = "interrupted"
                live.pty.write(b"\x03")
                await asyncio.sleep(0.5)
            break
    end = live.log.size
    text = _strip_echo_and_prompt(to_plain_text(live.log.read(start, end)), command)
    live.tracker.finish_heuristic(end)
    return RunResult(status, text, None, int((loop.time() - started) * 1000), block.id)


def _last_line(text: str) -> str:
    lines = [line for line in text.split("\n") if line.strip()]
    return lines[-1] if lines else ""


def _first_token(line: str) -> str:
    return re.split(r"[:\s]", line.strip(), maxsplit=1)[0]


def _same_prompt(prompt: str, line: str, command: str) -> bool:
    """Same final prompt character and same leading token (user@host)."""
    if not PROMPT_END.search(line) or command.strip() in line:
        return False
    return line.rstrip()[-1] == prompt.rstrip()[-1] and _first_token(line) == _first_token(prompt)


def _strip_echo_and_prompt(text: str, command: str) -> str:
    lines = text.split("\n")
    first = command.strip().split("\n")[0]
    if lines and first and first in lines[0]:
        lines = lines[1:]  # the terminal echoes what we typed
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and PROMPT_END.search(lines[-1]):
        lines.pop()  # the prompt that came back
    return "\n".join(lines).strip()
