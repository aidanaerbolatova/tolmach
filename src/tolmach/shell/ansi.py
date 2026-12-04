"""Turns raw terminal output into plain text for the AI and for search.

Terminal output is text mixed with control sequences: colours, cursor moves,
progress bars that redraw one line with carriage returns. A model should see
what a human would see at the end, so we replay the line-level effects.
"""

import re

_ERASE_TO_END = "\x01"  # stand-ins that survive the stripping below
_ERASE_LINE = "\x02"

_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ERASE = re.compile(r"\x1b\[([012]?)K")
_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CHARSET = re.compile(r"\x1b[()*+][0-9A-Za-z]")
_OTHER_ESC = re.compile(r"\x1b[@-Z\\-_=>78]?")
_CONTROL = re.compile(r"[\x00\x03-\x07\x0b-\x0c\x0e-\x1f\x7f]")


def to_plain_text(raw: bytes) -> str:
    text = raw.decode("utf-8", "replace")
    text = _OSC.sub("", text)
    text = _ERASE.sub(lambda m: _ERASE_LINE if m.group(1) == "2" else _ERASE_TO_END, text)
    text = _CSI.sub("", text)
    text = _CHARSET.sub("", text)
    text = _OTHER_ESC.sub("", text)
    text = _CONTROL.sub("", text)
    lines = [_render_line(line) for line in text.split("\n")]
    return "\n".join(lines)


def _render_line(line: str) -> str:
    """Apply carriage returns, backspaces and line erases within one line."""
    if not any(c in line for c in "\r\b\x01\x02"):
        return line.rstrip()
    cells: list[str] = []
    pos = 0
    for ch in line:
        if ch == "\r":
            pos = 0
        elif ch == "\b":
            pos = max(pos - 1, 0)
        elif ch == _ERASE_TO_END:
            del cells[pos:]
        elif ch == _ERASE_LINE:
            cells.clear()
        else:
            if pos < len(cells):
                cells[pos] = ch
            else:
                cells.extend(" " * (pos - len(cells)))
                cells.append(ch)
            pos += 1
    return "".join(cells).rstrip()


def truncate_middle(text: str, limit: int) -> tuple[str, bool]:
    """Keep the head (60%) and the tail (40%); errors tend to be at the ends."""
    if len(text) <= limit:
        return text, False
    head = text[: int(limit * 0.6)]
    tail = text[-int(limit * 0.4) :]
    skipped = text[len(head) : len(text) - len(tail)].count("\n")
    return f"{head}\n… {skipped} lines omitted …\n{tail}", True
