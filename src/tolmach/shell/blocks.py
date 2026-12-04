"""Tracks command boundaries ("blocks") from shell-integration markers.

With integration the local zsh announces: prompt shown (A), command text (cmd),
output begins (C), command finished with a code (D). Where there are no markers
(inside ssh, for example) the AI runner opens and closes "heuristic" blocks
itself for the commands it sends.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from tolmach.shell.osc import Marker
from tolmach.storage.db import new_id, now


@dataclass
class Block:
    session_id: str
    seq: int
    command: str
    origin: str  # 'user' | 'ai'
    detection: str  # 'osc133' | 'heuristic'
    log_start: int
    cwd: str | None = None
    id: str = field(default_factory=new_id)
    exit_code: int | None = None
    fullscreen: bool = False
    log_end: int | None = None
    started_at: str = field(default_factory=now)
    finished_at: str | None = None


class BlockTracker:
    def __init__(
        self,
        session_id: str,
        nonce: str,
        next_seq: int,
        on_start: Callable[[Block], None],
        on_end: Callable[[Block], None],
    ) -> None:
        self.session_id = session_id
        self.nonce = nonce
        self._seq = next_seq
        self._on_start = on_start
        self._on_end = on_end
        self.integrated = False  # have we ever seen a prompt marker?
        self.at_prompt = False  # integrated shell is waiting for input
        self.alt_screen = False
        self.cwd: str | None = None
        self.current: Block | None = None  # open osc133 block
        self.heuristic: Block | None = None  # open AI-run block without markers
        self._pending_command: str | None = None
        self.next_origin = "user"

    def handle(self, marker: Marker) -> None:
        if marker.kind == "cwd":
            self.cwd = marker.value
        elif marker.kind == "alt":
            self.alt_screen = marker.on
            block = self.heuristic or self.current
            if marker.on and block:
                block.fullscreen = True
        elif marker.kind == "cmd":
            # Only our own shell knows the nonce; `cat evil.txt` cannot forge this.
            if marker.nonce == self.nonce:
                self._pending_command = marker.value
        elif marker.kind == "A":
            self.integrated = True
            self.at_prompt = True
        elif marker.kind == "C":
            self.at_prompt = False
            if self._pending_command is not None and self.current is None:
                self.current = self._open(self._pending_command, "osc133", marker.end)
            self._pending_command = None
        elif marker.kind == "D" and self.current:
            self.current.exit_code = marker.exit_code
            self._close(self.current, marker.start)
            self.current = None

    def start_heuristic(self, command: str, offset: int) -> Block:
        self.next_origin = "ai"
        self.heuristic = self._open(command, "heuristic", offset)
        return self.heuristic

    def finish_heuristic(self, offset: int) -> None:
        if self.heuristic:
            self._close(self.heuristic, offset)
            self.heuristic = None

    def abort(self, offset: int) -> None:
        """The shell died: close whatever is still open."""
        self.finish_heuristic(offset)
        if self.current:
            self._close(self.current, offset)
            self.current = None

    def _open(self, command: str, detection: str, offset: int) -> Block:
        block = Block(
            session_id=self.session_id,
            seq=self._seq,
            command=command,
            origin=self.next_origin,
            detection=detection,
            log_start=offset,
            cwd=self.cwd,
        )
        self._seq += 1
        self.next_origin = "user"
        self._on_start(block)
        return block

    def _close(self, block: Block, offset: int) -> None:
        block.log_end = offset
        block.finished_at = now()
        self._on_end(block)
