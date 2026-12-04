"""Append-only raw output log of one session.

Every byte the PTY produced is stored as-is. Blocks refer to byte offsets in
this file, and replaying the file into xterm.js reproduces the screen exactly.
"""

import contextlib
import os
from pathlib import Path


class SessionLog:
    def __init__(self, path: Path, limit: int) -> None:
        self.path = path
        self.limit = limit
        self._fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        self.size = os.fstat(self._fd).st_size
        self.full = self.size >= limit

    def append(self, data: bytes) -> None:
        if self.full:
            return
        if self.size + len(data) > self.limit:
            data = data[: self.limit - self.size]
            self.full = True
        os.write(self._fd, data)
        self.size += len(data)

    def read(self, start: int, end: int | None = None) -> bytes:
        return read_log(self.path, start, self.size if end is None else end)

    def close(self) -> None:
        with contextlib.suppress(OSError):
            os.close(self._fd)


def read_log(path: Path, start: int, end: int) -> bytes:
    if end <= start or not path.exists():
        return b""
    with open(path, "rb") as f:
        f.seek(max(start, 0))
        return f.read(end - max(start, 0))


def log_path(data_dir: Path, session_id: str) -> Path:
    return data_dir / "logs" / f"{session_id}.log"
