import json
import time
from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from tolmach.app import create_app

TOKEN = "test-token"
PORT = 8765
# The test client says "testserver" on WebSocket handshakes unless told otherwise.
ORIGIN = {"origin": f"http://127.0.0.1:{PORT}", "host": f"127.0.0.1:{PORT}"}


@pytest.fixture
def client(tmp_path, monkeypatch) -> Iterator[TestClient]:
    """The full app against a temporary data dir, a bare zsh and a fake AI."""
    zdotdir = tmp_path / "zdot"
    zdotdir.mkdir()
    monkeypatch.setenv("TOLMACH_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("TOLMACH_FAKE_AI", "1")
    monkeypatch.setenv("SHELL", "/bin/zsh")
    monkeypatch.setenv("ZDOTDIR", str(zdotdir))  # do not load the developer's own zshrc
    app = create_app(token=TOKEN, port=PORT)
    with TestClient(
        app, base_url=f"http://127.0.0.1:{PORT}", headers={"x-tolmach-token": TOKEN}
    ) as test_client:
        yield test_client


def local_host(client: TestClient) -> str:
    return next(
        h["id"] for h in client.get("/api/bootstrap").json()["hosts"] if h["kind"] == "local"
    )


def read_until(ws, done: Callable[[bytes, list[dict]], bool], limit: float = 10.0):
    """Collects terminal bytes and JSON events until `done` says stop."""
    data, events = b"", []
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        message = ws.receive()
        if message.get("bytes") is not None:
            data += message["bytes"]
        elif message.get("text"):
            events.append(json.loads(message["text"]))
        if done(data, events):
            return data, events
    raise AssertionError(f"timed out; got {data[-300:]!r} {events[-3:]}")
