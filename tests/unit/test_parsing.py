import base64

import pytest

from tolmach.ai.context import blocks_context
from tolmach.shell.ansi import to_plain_text, truncate_middle
from tolmach.shell.blocks import Block, BlockTracker
from tolmach.shell.osc import OscScanner
from tolmach.ssh.config_import import read_ssh_hosts

CMD = base64.b64encode(b"ls -la").decode()
STREAM = (
    b"\x1b]133;A\x07prompt% "
    + f"\x1b]7770;cmd;n0nce;{CMD}\x07".encode()
    + b"\x1b]133;C\x07file1\r\nfile2\r\n"
    + b"\x1b]133;D;3\x07\x1b]7;file://mac/Users/me/my%20dir\x1b\\\x1b]133;A\x07"
)


def scan(chunks: list[bytes]) -> list:
    scanner = OscScanner()
    return [m for chunk in chunks for m in scanner.feed(chunk)]


def test_scanner_finds_all_markers() -> None:
    markers = scan([STREAM])
    assert [m.kind for m in markers] == ["A", "cmd", "C", "D", "cwd", "A"]
    assert markers[1].value == "ls -la" and markers[1].nonce == "n0nce"
    assert markers[3].exit_code == 3
    assert markers[4].value == "/Users/me/my dir"
    # Offsets point into the stream: output lies between C's end and D's start.
    assert STREAM[markers[2].end : markers[3].start] == b"file1\r\nfile2\r\n"


@pytest.mark.parametrize("cut", range(1, len(STREAM)))
def test_scanner_survives_a_split_at_any_position(cut: int) -> None:
    whole = scan([STREAM])
    split = scan([STREAM[:cut], STREAM[cut:]])
    assert [(m.kind, m.start, m.end, m.value) for m in split] == [
        (m.kind, m.start, m.end, m.value) for m in whole
    ]


def test_scanner_alt_screen_and_garbage() -> None:
    markers = scan(
        [b"\x1b[?1049h vim \x1b[?1049l\x1b[31mred\x1b[0m \x1b]133;Z\x07 \x1b]7770;cmd;x;!!\x07"]
    )
    assert [(m.kind, m.on) for m in markers] == [("alt", True), ("alt", False)]


def make_tracker() -> tuple[BlockTracker, list[Block]]:
    ended: list[Block] = []
    return BlockTracker("s", "n0nce", 0, lambda b: None, ended.append), ended


def test_tracker_builds_a_block() -> None:
    tracker, ended = make_tracker()
    for marker in scan([STREAM]):
        tracker.handle(marker)
    assert len(ended) == 1
    block = ended[0]
    assert (block.command, block.exit_code, block.origin) == ("ls -la", 3, "user")
    assert STREAM[block.log_start : block.log_end] == b"file1\r\nfile2\r\n"
    assert tracker.at_prompt and tracker.cwd == "/Users/me/my dir"


def test_tracker_ignores_a_forged_command_marker() -> None:
    tracker, ended = make_tracker()
    forged = STREAM.replace(b"n0nce", b"wrong")
    for marker in scan([forged]):
        tracker.handle(marker)
    assert ended == []


def test_plain_text_strips_colours_and_replays_carriage_returns() -> None:
    raw = b"\x1b[1;32mok\x1b[0m\r\n 10%\r 50%\r100%\r\nab\x08c\r\nlong text\r\x1b[Kshort\r\n"
    assert to_plain_text(raw).split("\n")[:4] == ["ok", "100%", "ac", "short"]


def test_plain_text_tolerates_broken_utf8_and_osc() -> None:
    assert to_plain_text(b"\x1b]0;title\x07caf\xc3\xa9 \xff!") == "café �!"


def test_truncate_middle_keeps_both_ends() -> None:
    text = "\n".join(f"line {i}" for i in range(1000))
    short, truncated = truncate_middle(text, 200)
    assert truncated and short.startswith("line 0") and short.endswith("line 999")
    assert "lines omitted" in short
    assert truncate_middle("tiny", 200) == ("tiny", False)


def test_blocks_context_respects_budget_and_order() -> None:
    blocks = [
        {"command": f"cmd{i}", "exit_code": i % 2, "output_text": "x" * 5000} for i in range(6)
    ]
    text = blocks_context(blocks, 4000)
    assert len(text) < 4600
    assert text.index("cmd4") < text.index("cmd5")  # chronological
    assert "$ cmd5 [exit 1]" in text and "cmd0" not in text


def test_ssh_config_import(tmp_path) -> None:
    (tmp_path / "extra.conf").write_text("Host db\n  HostName 10.0.0.2\n")
    config = tmp_path / "config"
    config.write_text(
        "Include extra.conf\n"
        "Host *\n  User fallback\n"
        "Host api web\n  HostName=10.0.0.1\n  User deploy\n"
        "Host *.internal !bastion\n  User x\n"
    )
    hosts = read_ssh_hosts(config)
    assert [h["alias"] for h in hosts] == ["db", "api", "web"]
    assert hosts[1] == {"alias": "api", "hostname": "10.0.0.1", "user": "deploy"}
