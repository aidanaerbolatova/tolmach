"""Masks secrets before any terminal text leaves the machine.

This is a safety net, not a guarantee: a secret in an unusual format will pass.
"""

import re

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "private-key",
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S
        ),
    ),
    ("aws-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("jwt", re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}\b")),
    ("bearer", re.compile(r"(?i)(?<=bearer )[\w.~+/=-]{16,}")),
    ("basic-auth", re.compile(r"(?i)(?<=basic )[A-Za-z0-9+/=]{16,}")),
    ("url-password", re.compile(r"(?<=://)([^/\s:@]+):([^/\s@]+)(?=@)")),
    ("api-key", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{20,}\b")),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}\b")),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("google-key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    (
        "secret",
        re.compile(
            r"(?i)\b([\w-]*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)[\w-]*)"
            r"(\s*[=:]\s*)(\"[^\"\n]+\"|'[^'\n]+'|[^\s,;&]+)"
        ),
    ),
]


def redact(text: str, extra_patterns: list[str] | None = None) -> str:
    for label, pattern in _PATTERNS:
        if label == "secret":
            text = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED:secret]", text)
        elif label == "url-password":
            text = pattern.sub(lambda m: f"{m.group(1)}:[REDACTED:password]", text)
        else:
            text = pattern.sub(f"[REDACTED:{label}]", text)
    for source in extra_patterns or []:
        try:
            text = re.sub(source, "[REDACTED:custom]", text)
        except re.error:
            continue  # a broken user pattern must not break the chat
    return text
