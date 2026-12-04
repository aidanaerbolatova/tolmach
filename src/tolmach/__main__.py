"""Entry point: `tolmach` opens the app window, `tolmach --dev` serves a browser."""

import argparse
import socket
import threading
import time

import uvicorn

from tolmach import __version__
from tolmach.app import create_app
from tolmach.config import FRONTEND_DIR
from tolmach.security import new_token


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _server(token: str, port: int) -> uvicorn.Server:
    config = uvicorn.Config(
        create_app(token=token, port=port),
        host="127.0.0.1",  # loopback only: never reachable from the network
        port=port,
        log_level="warning",
        access_log=False,  # the token travels in WebSocket URLs; keep it out of logs
    )
    return uvicorn.Server(config)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tolmach", description=__doc__)
    parser.add_argument("--version", action="version", version=f"tolmach {__version__}")
    parser.add_argument("--dev", action="store_true", help="no window; print a URL for a browser")
    parser.add_argument("--port", type=int, default=0, help="port to listen on (default: random)")
    args = parser.parse_args(argv)

    if not (FRONTEND_DIR / "vendor" / "xterm.js").exists():
        print("Frontend libraries are missing. Run: ./scripts/fetch_vendor.sh")
        return 1

    token = new_token()
    port = args.port or _free_port()
    url = f"http://127.0.0.1:{port}/?token={token}"
    server = _server(token, port)

    if args.dev:
        print(f"Tolmach is running. Open:\n  {url}", flush=True)
        server.run()
        return 0

    import webview  # imported late: tests and --dev do not need a GUI toolkit

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started and thread.is_alive():
        time.sleep(0.02)
    webview.create_window("Tolmach", url, width=1440, height=900, min_size=(900, 500))
    webview.start()  # blocks until the window is closed
    server.should_exit = True  # runs the shutdown hooks: closes PTYs and the database
    thread.join(timeout=6)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
