"""Builds the terminal context that accompanies a user message."""

from typing import Any

from tolmach.shell.ansi import truncate_middle


def blocks_context(blocks: list[dict[str, Any]], budget: int) -> str:
    """Formats recent command blocks, newest last. Newer blocks get more room."""
    chosen: list[str] = []
    remaining = budget
    for index, block in enumerate(reversed(blocks)):
        if remaining < 200:
            break
        cap = min(remaining, budget // 2 if index == 0 else budget // 4)
        output, _ = truncate_middle((block.get("output_text") or "").strip(), cap)
        status = "" if block.get("exit_code") in (None, 0) else f" [exit {block['exit_code']}]"
        entry = f"$ {block.get('command') or ''}{status}\n{output}".rstrip()
        chosen.append(entry)
        remaining -= len(entry)
    return "\n\n".join(reversed(chosen))


def compose_user_text(
    text: str,
    *,
    cwd: str | None,
    blocks_text: str,
    screen_text: str,
    attachments: list[str],
) -> str:
    """The text the model receives: context first, the user's words last."""
    sections = []
    if cwd:
        sections.append(f"<cwd>{cwd}</cwd>")
    if blocks_text:
        sections.append(f"<recent_commands>\n{blocks_text}\n</recent_commands>")
    if screen_text:
        sections.append(f"<terminal_screen>\n{screen_text}\n</terminal_screen>")
    for attachment in attachments:
        sections.append(f"<selected_text>\n{attachment}\n</selected_text>")
    sections.append(text)
    return "\n\n".join(sections)
