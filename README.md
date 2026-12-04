# Tolmach

A macOS terminal with session history and a built-in AI interpreter that explains every
command before you run it.

*Tolmach* (толмач) is an old Russian word for an interpreter: someone who translates between
two people. Here it translates between you and the shell — from a plain-language question to
a command, and from a command and its output back to plain language.

> **Status: working prototype.** See [Limitations](#limitations) for what has not been
> verified yet.

## Why

Debugging a server usually means bouncing between an AI chat and a terminal: describe the
problem, copy a command you only half understand, paste the output back, repeat. Tolmach puts
both in one window:

- **Left** — your machines and past sessions. Open yesterday's session, read what happened,
  press *Resume* to reconnect to the same server.
- **Center** — a real terminal: zsh, ssh, vim and htop work as usual.
- **Right** — an assistant that sees your recent commands and their output. It proposes a
  command as a card: what it does, every flag explained, a risk level. You click **Run**; it
  reads the output and explains what it means.

**A command never runs without your click.** There is no auto-run mode, not even as a setting.

## Features

- **Session history** — every session is recorded and searchable; ended sessions replay their
  full scrollback. Sessions survive a window reload. Empty sessions are not kept; private
  sessions leave nothing behind.
- **Saved SSH hosts** — name, `user@host`, port and private key file; one click opens a new
  session on that machine. Hosts can be imported from `~/.ssh/config`. Tolmach calls your
  system `ssh`, so keys, the agent, jump hosts and 2FA work as they always do.
- **Command blocks** (local zsh) — each command with its exit status, with buttons to copy it,
  ask the assistant about it, or save it as a snippet.
- **Assistant** — Claude or Gemini behind one provider interface. Explains selected text (⌘E),
  explains failures, proposes the next diagnostic step.
- **Safety rails** — secrets are masked before anything leaves your Mac; a local risk check
  can only raise the model's own risk estimate; destructive commands need a second
  confirmation; per-host AI policy (`auto` / `ask` / `off`); "show me exactly what was sent".
- **Comfort** — snippets with `{{parameters}}`, command palette (⌘K), full-text search across
  commands, output and chats (⇧⌘F), light and dark themes, a Dock icon.

## How it works

```
keyboard → xterm.js ─WebSocket─▶ FastAPI ─▶ PTY master ⇄ PTY slave ─▶ zsh ─▶ ssh ─▶ server
                    ◀─────────── bytes, block events ◀─────────────────────┘
```

- **Backend** (Python, FastAPI). `pty.fork()` starts your login shell on a pseudo-terminal.
  An asyncio reader forwards its output to the window and appends it to a per-session log.
  The shell belongs to the backend, not to the window: a reload reconnects to it and replays
  what was missed. Flow control pauses reading when the window falls behind.
- **Blocks.** The local zsh starts with a small integration (through `ZDOTDIR`; your own
  config is loaded first, unchanged) that prints invisible OSC 133 markers around each
  command. A streaming scanner turns them into blocks with byte offsets into the log. The
  command text carries a per-session nonce, so output such as `cat evil.txt` cannot forge
  one. Inside ssh, where there are no markers, the end of a command is detected by the
  prompt coming back.
- **Assistant.** The model has exactly one tool, `propose_command`. The orchestrator turns
  each call into a card, waits for your decision, types the command into the terminal,
  collects the output, masks secrets and returns it as the tool result.
- **Storage.** SQLite (WAL, FTS5 for search, numbered migrations) for metadata, plus an
  append-only raw log per session. API keys live in the macOS Keychain.
- **Frontend.** Plain JavaScript modules and [xterm.js](https://xtermjs.org), no framework
  and no build step, shown in a native window by [pywebview](https://pywebview.flowrl.com).

## Security model

A local server that can start shells is remote code execution for anyone who can reach it.
Tolmach closes that door:

- it listens on `127.0.0.1` only, on a random port;
- a random launch token is required on every request and WebSocket;
- the `Host` header is checked (against DNS rebinding) and so is `Origin` (against
  cross-site WebSocket hijacking);
- a strict Content-Security-Policy; libraries are bundled, never loaded from a CDN;
- model output and terminal output are untrusted: markdown is sanitised with DOMPurify and
  output is inserted as text.

**Your data.** Sessions are recorded on your Mac in `~/Library/Application Support/Tolmach`,
including any secrets that a command prints. Use a *private session* for work that should
not be kept. When you use the assistant, recent commands and their output are sent to the
provider you chose (Anthropic or Google). Masking catches common secret formats but is not a
guarantee. Before using it on work servers, check that your company allows this, and set a
host's AI policy to `ask` or `off` if in doubt.

## Getting started

Requirements: macOS 13 or later, [uv](https://docs.astral.sh/uv/) (it installs Python 3.12
for you) and Node.js (only once, to download the frontend libraries).

```bash
git clone https://github.com/aidanaerbolatova/tolmach.git
cd tolmach
uv sync
./scripts/fetch_vendor.sh
uv run tolmach
```

To start it from the Dock or Launchpad instead of a terminal:

```bash
./scripts/make_app.sh   # builds ~/Applications/Tolmach.app; logs go to ~/Library/Logs/Tolmach.log
```

The app runs the code from this folder's `.venv`, so it picks up changes on the next start;
rebuild it only if the folder moves.

The terminal works without any API key. To use the assistant, add an Anthropic or Google AI
key in Settings (⌘,). To try the assistant's interface without a key or any cost:

```bash
TOLMACH_FAKE_AI=1 uv run tolmach
```

### Shortcuts

| Keys | Action |
|---|---|
| ⌘T | New local session |
| ⌘K | Command palette |
| ⌘1 … ⌘9 | Switch between live sessions |
| ⌘F / ⇧⌘F | Find in this terminal / search all sessions |
| ⌘E | Ask the assistant about the selected text |
| ⌘I / ⌘B | Show or hide the assistant / the sidebar |
| ⌘↑ / ⌘↓ | Jump between command blocks |
| ⌘W | Close the current session |
| ⌘, | Settings |

## Development

```bash
uv run python -m tolmach --dev   # serve a browser tab instead of opening a window
uv run pytest                    # tests start a real zsh in a real PTY
uv run ruff check && uv run ruff format --check
```

Tests never call paid APIs: they use the scripted fake provider. `TOLMACH_HOME=/some/dir`
keeps a separate data folder so experiments do not touch your history.

```
src/tolmach/
  pty/        pseudo-terminal process and live session manager
  shell/      zsh integration, OSC scanner, command blocks, ANSI to plain text
  ai/         provider adapters, orchestrator, risk check, secret masking, prompts
  api/        REST and WebSocket endpoints
  storage/    SQLite access, migrations, raw session logs
  ssh/        ~/.ssh/config import
frontend/     index.html, css/, js/ (vendor/ is downloaded by scripts/fetch_vendor.sh)
scripts/      vendor download, app icon, Tolmach.app builder
tests/        unit tests and end-to-end tests against the real API
docs/         design spec and implementation plan (in Russian)
```

## Limitations

- macOS only.
- Command blocks exist for local zsh only; remote shells use a prompt heuristic.
- A running process does not survive quitting the app (its history does, and *Resume* starts
  a new shell in the same place).
- The Gemini adapter and the real Claude calls are covered by the fake provider in tests,
  not by automated calls to the real APIs.
- `Tolmach.app` from `make_app.sh` depends on the source folder; there is no standalone
  package to hand to someone else yet.

Design documents (in Russian): [docs/SPEC.md](docs/SPEC.md), [docs/PLAN.md](docs/PLAN.md).

## License

[MIT](LICENSE)
