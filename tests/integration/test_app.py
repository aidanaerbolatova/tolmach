"""End-to-end tests: a real zsh in a real PTY behind the real HTTP/WebSocket API."""

import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.conftest import ORIGIN, PORT, TOKEN, local_host, read_until


def open_terminal(client: TestClient, session_id: str, offset: int = 0):
    return client.websocket_connect(
        f"/ws/terminal/{session_id}?token={TOKEN}&from={offset}", headers=ORIGIN
    )


def new_session(client: TestClient) -> str:
    return client.post("/api/sessions", json={"host_id": local_host(client)}).json()["id"]


def wait_for(check, limit: float = 10.0):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


# --- access control ----------------------------------------------------------


def test_api_requires_the_token(client: TestClient) -> None:
    assert client.get("/api/bootstrap").status_code == 200
    assert client.get("/api/bootstrap", headers={"x-tolmach-token": "wrong"}).status_code == 403


def test_api_rejects_foreign_host_and_origin(client: TestClient) -> None:
    assert client.get("/api/bootstrap", headers={"host": "evil.example"}).status_code == 403
    assert client.get("/", headers={"host": "evil.example"}).status_code == 403
    response = client.get("/api/bootstrap", headers={"origin": "https://evil.example"})
    assert response.status_code == 403


@pytest.mark.parametrize(
    ("query", "headers"),
    [
        ("token=wrong", ORIGIN),
        (f"token={TOKEN}", {"origin": "https://evil.example"}),
        (f"token={TOKEN}", {}),  # no Origin at all
        (f"token={TOKEN}", ORIGIN | {"host": "evil.example"}),
    ],
)
def test_websocket_rejects_strangers(client: TestClient, query: str, headers: dict) -> None:
    session_id = new_session(client)
    for path in ("terminal", "chat"):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(f"/ws/{path}/{session_id}?{query}", headers=headers):
                pass


def test_pages_carry_a_content_security_policy(client: TestClient) -> None:
    policy = client.get("/").headers["content-security-policy"]
    assert "default-src 'self'" in policy and f"ws://127.0.0.1:{PORT}" in policy


# --- terminal ----------------------------------------------------------------


def test_shell_runs_commands_and_reports_blocks(client: TestClient) -> None:
    session_id = new_session(client)
    with open_terminal(client, session_id) as ws:
        read_until(ws, lambda data, events: b"\x1b]133;A" in data)
        ws.send_bytes(b"echo to$((40+2))lmach; false\r")
        data, events = read_until(
            ws, lambda data, events: any(e["type"] == "block_end" for e in events)
        )
        assert b"to42lmach" in data
        ended = next(e for e in events if e["type"] == "block_end")["block"]
        assert ended["command"] == "echo to$((40+2))lmach; false" and ended["exit_code"] == 1

        ws.send_text('{"type": "resize", "cols": 97, "rows": 31}')
        ws.send_bytes(b"stty size\r")
        data, _ = read_until(ws, lambda data, events: b"31 97" in data)

    blocks = wait_for(lambda: client.get(f"/api/sessions/{session_id}/blocks").json())
    assert blocks[0]["exit_code"] == 1
    block = client.get(f"/api/blocks/{blocks[0]['id']}").json()
    assert block["output_text"].strip() == "to42lmach"
    hits = client.get("/api/search", params={"q": "to42lmach"}).json()
    assert hits and hits[0]["session_id"] == session_id


def test_session_survives_a_reconnect_and_can_be_resumed(client: TestClient) -> None:
    session_id = new_session(client)
    with open_terminal(client, session_id) as ws:
        read_until(ws, lambda data, events: b"\x1b]133;A" in data)
        ws.send_bytes(b"echo first-$((1+1))\r")
        read_until(ws, lambda data, events: b"first-2" in data)
    # The socket is gone but the shell is still alive: reconnect and replay.
    with open_terminal(client, session_id) as ws:
        data, events = read_until(ws, lambda data, events: b"first-2" in data)
        assert events[0]["type"] == "attached"
        ws.send_bytes(b"exit\r")
        read_until(ws, lambda data, events: any(e["type"] == "exit" for e in events))

    wait_for(lambda: client.get(f"/api/sessions/{session_id}").json()["status"] == "ended")
    assert b"first-2" in client.get(f"/api/sessions/{session_id}/log").content

    assert client.post(f"/api/sessions/{session_id}/resume").json()["status"] == "live"
    with open_terminal(client, session_id) as ws:
        data, _ = read_until(ws, lambda data, events: b"\x1b]133;A" in data)
        assert b"session resumed" in data and b"first-2" in data

    client.delete(f"/api/sessions/{session_id}")
    assert client.get(f"/api/sessions/{session_id}").status_code == 404


def test_shell_history_is_not_written_into_the_app(client: TestClient) -> None:
    # macOS /etc/zshrc picks HISTFILE from ZDOTDIR, which points at our
    # integration folder while it runs; the user's history must stay theirs.
    session_id = new_session(client)
    with open_terminal(client, session_id) as ws:
        read_until(ws, lambda data, events: b"\x1b]133;A" in data)
        ws.send_bytes(b'print -r -- "H=[$HISTFILE]"\r')
        data, _ = read_until(ws, lambda data, events: b"]\r\n" in data and b"H=[" in data)
    assert b"shell/integration" not in data


def test_empty_sessions_leave_no_history(client: TestClient) -> None:
    empty, used, pinned = new_session(client), new_session(client), new_session(client)
    client.patch(f"/api/sessions/{pinned}", json={"pinned": True})
    with open_terminal(client, used) as ws:
        read_until(ws, lambda data, events: b"\x1b]133;A" in data)
        ws.send_bytes(b"\r")  # even a bare Enter means the session was used
        read_until(ws, lambda data, events: b"\x1b]133;A" in data)  # the next prompt
    for session_id in (empty, used, pinned):
        client.post(f"/api/sessions/{session_id}/close")

    def status(session_id: str) -> str:
        response = client.get(f"/api/sessions/{session_id}")
        return "gone" if response.status_code == 404 else response.json()["status"]

    wait_for(lambda: [status(s) for s in (empty, used, pinned)] == ["gone", "ended", "ended"])

    # A resumed session keeps its history even if nothing new happens in it.
    client.post(f"/api/sessions/{used}/resume")
    client.post(f"/api/sessions/{used}/close")
    wait_for(lambda: status(used) == "ended")


def test_hosts_validation(client: TestClient) -> None:
    bad = client.post("/api/hosts", json={"name": "x", "kind": "ssh", "ssh_target": "-oEvil=1"})
    assert bad.status_code == 422
    good = client.post(
        "/api/hosts",
        json={"name": "prod", "kind": "ssh", "ssh_target": "prod-1", "env_label": "prod"},
    ).json()
    assert good["ai_policy"] == "ask"  # production hosts ask before sharing output


# --- chat --------------------------------------------------------------------


def chat_until(ws, kind: str, limit: int = 60) -> list[dict]:
    events = []
    for _ in range(limit * 20):
        events.append(ws.receive_json())
        if events[-1]["type"] == kind:
            return events
    raise AssertionError(f"no {kind} event: {events[-5:]}")


def run_chat(client: TestClient, session_id: str) -> dict:
    with open_terminal(client, session_id) as term:
        read_until(term, lambda data, events: len(data) > 0)
        time.sleep(0.5)  # let the prompt settle
        with client.websocket_connect(f"/ws/chat/{session_id}?token={TOKEN}", headers=ORIGIN) as ws:
            ws.send_json({"type": "user_message", "text": "what system is this?"})
            events = chat_until(ws, "proposal")
            proposal = events[-1]["proposal"]
            assert proposal["command"] == "uname -a" and proposal["risk"] == "read_only"
            ws.send_json(
                {"type": "decide", "proposal_id": proposal["id"], "decision": {"action": "run"}}
            )
            events = chat_until(ws, "done")
    statuses = [e["status"] for e in events if e["type"] == "proposal_status"]
    assert statuses == ["running", "completed"]
    return client.get(f"/api/sessions/{session_id}/last-request").json()


def test_chat_runs_a_command_with_shell_integration(client: TestClient) -> None:
    session_id = new_session(client)
    request = run_chat(client, session_id)
    result = request["messages"][-1]["tool_results"][0]["content"]
    assert result["status"] == "completed" and result["exit_code"] == 0
    assert "Darwin" in result["output"]
    history = client.get(f"/api/sessions/{session_id}/messages").json()
    assert [m["role"] for m in history["messages"]] == ["user", "assistant", "assistant"]
    assert history["messages"][1]["proposals"][0]["status"] == "completed"
    assert history["usage"]["input_tokens"] == 200


def test_chat_runs_a_command_without_markers(client: TestClient) -> None:
    client.patch("/api/settings", json={"shell_integration": False})
    request = run_chat(client, new_session(client))
    result = request["messages"][-1]["tool_results"][0]["content"]
    assert result["status"] == "completed" and result["exit_code"] is None
    assert result["output"].startswith("Darwin") and "uname -a" not in result["output"]


def test_rejected_and_dangerous_commands(client: TestClient) -> None:
    session_id = new_session(client)
    with client.websocket_connect(f"/ws/chat/{session_id}?token={TOKEN}", headers=ORIGIN) as ws:
        ws.send_json({"type": "user_message", "text": "hi"})
        proposal = chat_until(ws, "proposal")[-1]["proposal"]
        # Editing the command into something destructive must not slip through.
        decision = {"action": "run", "command": "rm -rf /tmp/tolmach-nope"}
        ws.send_json({"type": "decide", "proposal_id": proposal["id"], "decision": decision})
        status = chat_until(ws, "proposal_status")[-1]
        assert status["needs"] == "confirm" and status["risk"] == "destructive"
        ws.send_json(
            {"type": "decide", "proposal_id": proposal["id"], "decision": {"action": "reject"}}
        )
        chat_until(ws, "done")
    request = client.get(f"/api/sessions/{session_id}/last-request").json()
    assert request["messages"][-1]["tool_results"][0]["content"]["status"] == "rejected"


def test_secrets_are_masked_before_the_model_sees_them(client: TestClient) -> None:
    session_id = new_session(client)
    with open_terminal(client, session_id) as term:
        read_until(term, lambda data, events: b"\x1b]133;A" in data)
        term.send_bytes(b"echo password=hunter2\r")
        read_until(term, lambda data, events: any(e["type"] == "block_end" for e in events))
    wait_for(lambda: client.get(f"/api/sessions/{session_id}/blocks").json())
    with client.websocket_connect(f"/ws/chat/{session_id}?token={TOKEN}", headers=ORIGIN) as ws:
        ws.send_json({"type": "user_message", "text": "explain"})
        chat_until(ws, "proposal")
        ws.send_json({"type": "stop"})
        chat_until(ws, "done")
    sent = str(client.get(f"/api/sessions/{session_id}/last-request").json())
    assert "hunter2" not in sent and "[REDACTED:secret]" in sent


def test_unexpected_error_is_named_and_logged(client, monkeypatch, tmp_path):
    from tolmach.api import rest

    async def broken(request):
        raise RuntimeError("boom")

    monkeypatch.setattr(rest, "_sessions", lambda c: broken(None))
    with TestClient(
        client.app,
        base_url=str(client.base_url),
        headers=dict(client.headers),
        raise_server_exceptions=False,
    ) as quiet:
        response = quiet.get("/api/bootstrap")
    assert response.status_code == 500
    assert "RuntimeError: boom" in response.json()["detail"]
    assert "RuntimeError: boom" in (tmp_path / "data" / "errors.log").read_text()
