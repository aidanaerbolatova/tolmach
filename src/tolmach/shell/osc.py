"""Streaming scanner for the few escape sequences we care about.

The PTY delivers bytes in arbitrary chunks, so a sequence can be split between
two reads. The scanner keeps the unfinished tail and continues on the next feed.
It only observes the stream; nothing is removed from it.
"""

import base64
import binascii
import re
from dataclasses import dataclass
from urllib.parse import unquote

ESC = 0x1B
MAX_SEQUENCE = 8192  # give up on a "sequence" longer than this: it is not one
_ALT_SCREEN = re.compile(rb"\?(?:1049|1047|47)([hl])")


@dataclass
class Marker:
    """kind: 'A' prompt start, 'C' output start, 'D' command finished,
    'cwd', 'cmd' (command text), 'alt' (alternate screen on/off)."""

    kind: str
    start: int  # absolute offset of the sequence's first byte
    end: int  # absolute offset just past the sequence
    value: str = ""
    exit_code: int | None = None
    nonce: str = ""
    on: bool = False


class OscScanner:
    def __init__(self) -> None:
        self._pending = b""
        self._offset = 0  # absolute offset of the next byte to be fed

    def feed(self, chunk: bytes) -> list[Marker]:
        data = self._pending + chunk
        base = self._offset - len(self._pending)
        self._offset += len(chunk)
        self._pending = b""
        markers: list[Marker] = []
        i = 0
        while True:
            i = data.find(b"\x1b", i)
            if i < 0:
                break
            if i + 1 >= len(data):
                self._pending = data[i:]
                break
            kind = data[i + 1]
            if kind == 0x5D:  # ESC ] ... (BEL | ESC \)
                end, body_end = _find_osc_end(data, i + 2)
                if end < 0:
                    if len(data) - i < MAX_SEQUENCE:
                        self._pending = data[i:]
                        break
                    i += 2
                    continue
                marker = _parse_osc(data[i + 2 : body_end], base + i, base + end)
                if marker:
                    markers.append(marker)
                i = end
            elif kind == 0x5B:  # ESC [ params final
                end = i + 2
                while end < len(data) and not 0x40 <= data[end] <= 0x7E:
                    end += 1
                if end >= len(data):
                    if len(data) - i < 64:
                        self._pending = data[i:]
                        break
                    i += 2
                    continue
                found = _ALT_SCREEN.fullmatch(data[i + 2 : end + 1])
                if found:
                    on = found.group(1) == b"h"
                    markers.append(Marker("alt", base + i, base + end + 1, on=on))
                i = end + 1
            else:
                i += 2
        return markers


def _find_osc_end(data: bytes, start: int) -> tuple[int, int]:
    """Returns (offset past terminator, offset of body end) or (-1, -1)."""
    bel = data.find(b"\x07", start)
    st = data.find(b"\x1b\\", start)
    if bel >= 0 and (st < 0 or bel < st):
        return bel + 1, bel
    if st >= 0:
        return st + 2, st
    return -1, -1


def _parse_osc(body: bytes, start: int, end: int) -> Marker | None:
    text = body.decode("utf-8", "replace")
    code, _, rest = text.partition(";")
    if code == "133":
        letter, _, arg = rest.partition(";")
        if letter in ("A", "C"):
            return Marker(letter, start, end)
        if letter == "D":
            return Marker(
                "D", start, end, exit_code=int(arg) if arg.lstrip("-").isdigit() else None
            )
    elif code == "7":
        # file://hostname/path -> /path
        if rest.startswith("file://"):
            path = rest[7:]
            path = path[path.find("/") :] if "/" in path else ""
            if path:
                return Marker("cwd", start, end, value=unquote(path))
    elif code == "7770":
        parts = rest.split(";")
        if len(parts) == 3 and parts[0] == "cmd":
            try:
                command = base64.b64decode(parts[2], validate=True).decode("utf-8", "replace")
            except (binascii.Error, ValueError):
                return None
            return Marker("cmd", start, end, value=command, nonce=parts[1])
    return None
