"""Local risk check for a shell command.

The model states a risk level, but we do not take its word for it: this list
can only raise the level, never lower it.
"""

import re

LEVELS = ["read_only", "modifies", "destructive"]

_DESTRUCTIVE = [
    r"\brm\s+(-[a-zA-Z]*[rRf]|--recursive|--force)",
    r"\bdd\b.*\bof=",
    r"\bmkfs(\.\w+)?\b",
    r"\b(shutdown|reboot|halt|poweroff)\b",
    r"\binit\s+[06]\b",
    r"\bkill(all)?\s+(-9|-KILL|-SIGKILL)\b",
    r"\bpkill\b",
    r"\biptables\s+(-F|--flush)\b",
    r"\bufw\s+disable\b",
    r"\b(chmod|chown)\s+(-[a-zA-Z]*R|--recursive)",
    r"\btruncate\b",
    r"\b(drop|truncate)\s+(table|database|schema)\b",
    r"\bdelete\s+from\b",
    r"\b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z|da)?sh\b",
    r"\bgit\s+push\b.*(--force|-f\b)",
    r"\bgit\s+(reset\s+--hard|clean\s+-[a-zA-Z]*f)",
    r"\bdocker\s+(system\s+prune|volume\s+rm|rm|rmi)\b",
    r"\bkubectl\s+delete\b",
    r":\(\)\s*\{.*\};\s*:",  # fork bomb
    r">\s*/dev/(sd|nvme|disk)",
    r"\bfind\b.*\s-delete\b",
    r"\bcrontab\s+-r\b",
    r"\buserdel\b",
]

_MODIFIES = [
    r"\bsudo\b",
    r"(^|[^<>&0-9])>{1,2}\s*[^&\s>]",  # redirect into a file
    r"\btee\b",
    r"\b(mv|cp|ln|mkdir|rmdir|touch|rm|unlink)\b",
    r"\b(chmod|chown|chgrp)\b",
    r"\bsed\s+(-[a-zA-Z]*i|--in-place)",
    r"\b(systemctl|service)\b.*\b(start|stop|restart|reload|enable|disable|mask)\b",
    r"\bkill(all)?\b",
    r"\b(apt|apt-get|yum|dnf|apk|brew|pip|pip3|npm|gem)\s+(install|remove|purge|upgrade|update|uninstall|add|del)\b",
    r"\bdocker\s+(run|start|stop|restart|kill|exec|compose|build|pull)\b",
    r"\bkubectl\s+(apply|create|edit|patch|scale|rollout|exec|cordon|drain|label|annotate)\b",
    r"\b(insert\s+into|update\s+\w+\s+set|alter\s+table|create\s+(table|index|database))\b",
    r"\bgit\s+(commit|push|pull|merge|rebase|checkout|reset|stash|clean)\b",
    r"\b(iptables|ufw|sysctl\s+-w|mount|umount|swapoff|swapon)\b",
    r"\b(useradd|usermod|passwd|crontab\s+-e)\b",
]


def local_risk(command: str) -> str:
    # `\rm` and `command rm` bypass aliases but are still rm.
    normalized = re.sub(r"\\(?=\w)", "", command)
    normalized = re.sub(r"\s+", " ", normalized).strip().lower()
    if any(re.search(p, normalized) for p in _DESTRUCTIVE):
        return "destructive"
    if any(re.search(p, normalized) for p in _MODIFIES):
        return "modifies"
    return "read_only"


def final_risk(model_risk: str, command: str) -> str:
    model_level = LEVELS.index(model_risk) if model_risk in LEVELS else 1
    return LEVELS[max(model_level, LEVELS.index(local_risk(command)))]


def needs_confirmation(risk: str, env_label: str | None) -> bool:
    """A second, explicit confirmation before running."""
    return risk == "destructive" or (risk == "modifies" and env_label == "prod")
