"""Reads host aliases from ~/.ssh/config. The file is only read, never written."""

import glob
from pathlib import Path


def read_ssh_hosts(path: Path | None = None, _depth: int = 0) -> list[dict[str, str]]:
    """Returns [{alias, hostname, user}] for every concrete Host entry."""
    path = path or Path.home() / ".ssh" / "config"
    if _depth > 5 or not path.is_file():
        return []
    hosts: list[dict[str, str]] = []
    current: list[dict[str, str]] = []
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.replace("=", " ", 1).partition(" ")
        key, value = key.lower(), value.strip().strip('"')
        if key == "include":
            for pattern in value.split():
                base = Path(pattern).expanduser()
                if not base.is_absolute():
                    base = path.parent / pattern
                for match in sorted(glob.glob(str(base))):
                    hosts.extend(read_ssh_hosts(Path(match), _depth + 1))
        elif key == "host":
            # Patterns such as `*` or `!bastion` are rules, not machines.
            current = [
                {"alias": alias, "hostname": "", "user": ""}
                for alias in value.split()
                if not any(c in alias for c in "*?!")
            ]
            hosts.extend(current)
        elif key == "match":
            current = []
        elif key in ("hostname", "user"):
            for entry in current:
                entry[key] = entry[key] or value
    return hosts
