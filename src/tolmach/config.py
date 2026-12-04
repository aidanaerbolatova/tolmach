"""Paths and default settings. Model ids and prices live here, never in logic."""

import os
from pathlib import Path

APP_NAME = "Tolmach"
KEYRING_SERVICE = "tolmach"

PACKAGE_DIR = Path(__file__).parent
FRONTEND_DIR = Path(os.environ.get("TOLMACH_FRONTEND", PACKAGE_DIR.parent.parent / "frontend"))
INTEGRATION_DIR = PACKAGE_DIR / "shell" / "integration" / "zsh"


def data_dir() -> Path:
    """User data directory; TOLMACH_HOME overrides it (used by tests)."""
    override = os.environ.get("TOLMACH_HOME")
    base = (
        Path(override) if override else Path.home() / "Library" / "Application Support" / APP_NAME
    )
    base.mkdir(parents=True, exist_ok=True)
    os.chmod(base, 0o700)
    (base / "logs").mkdir(exist_ok=True)
    os.chmod(base / "logs", 0o700)
    return base


# Per-session raw log cap. Past it we stop recording (the session keeps working).
LOG_LIMIT_BYTES = 50 * 1024 * 1024
# How much of a log is replayed into the terminal when a session is opened.
REPLAY_BYTES = 2 * 1024 * 1024
# Flow control watermarks: unacknowledged bytes sent to the browser.
FLOW_HIGH = 2 * 1024 * 1024
FLOW_LOW = 512 * 1024

# Models offered in the UI. `fallbacks` marks models that accept the
# server-side refusal fallback (see ai/anthropic_provider.py).
ANTHROPIC_MODELS = [
    {"id": "claude-opus-5-5", "label": "Claude Opus 5.5", "fallbacks": True},
    {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5", "fallbacks": True},
    {"id": "claude-haiku-5-5", "label": "Claude Haiku 5.5", "fallbacks": False},
    {"id": "claude-fable-5-2", "label": "Claude Fable 5.2", "fallbacks": True},
]

DEFAULT_SETTINGS: dict = {
    "provider": "anthropic",
    "anthropic_model": "claude-opus-5-5",
    "gemini_model": "",  # chosen by the user from the live model list
    "ai_language": "Russian",
    "font_size": 13,
    "font_family": "Menlo, Monaco, monospace",
    "theme": "system",  # system | dark | light
    "scrollback": 10000,
    "shell_integration": True,
    "command_timeout": 60,  # seconds before the "still running" prompt
    "context_chars": 12000,  # budget for recent terminal blocks
    "result_chars": 8000,  # cap for one command result sent to the model
    "redaction_patterns": [],  # extra user regexes
    # USD per million tokens: [input, output]. Editable because prices change.
    "prices": {
        "claude-opus-5-5": [4.0, 20.0],
        "claude-sonnet-5-5": [2.0, 10.0],
        "claude-haiku-5-5": [0.1, 0.5],
        "claude-fable-5-2": [8.0, 40.0],
    },
}
