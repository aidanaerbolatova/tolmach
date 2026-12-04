"""Scripted provider: used by tests and by `TOLMACH_FAKE_AI=1` to try the UI
without an API key or any cost."""

import asyncio
import uuid
from collections.abc import AsyncIterator

from tolmach.ai.base import Done, Event, Message, TextDelta, ToolCall, ToolSpec, Usage


class FakeProvider:
    name = "fake"

    def __init__(self, script: list[Message] | None = None) -> None:
        # Each entry is the assistant message for the next call to stream().
        self.script = script
        self.requests: list[list[Message]] = []

    async def list_models(self) -> list[dict[str, str]]:
        return [{"id": "fake-1", "label": "Fake model"}]

    async def stream(
        self, *, model: str, system: str, messages: list[Message], tools: list[ToolSpec]
    ) -> AsyncIterator[Event]:
        self.requests.append(list(messages))
        if self.script is not None:
            reply = self.script.pop(0)
        elif messages[-1].role == "tool":
            result = messages[-1].tool_results[0].content
            reply = Message(
                "assistant",
                text=f"The command finished with status `{result.get('status')}`. "
                "This is a scripted demo answer.",
            )
        else:
            reply = Message(
                "assistant",
                text="Demo mode: let's look at the system first.",
                tool_calls=[
                    ToolCall(
                        id=f"call_{uuid.uuid4().hex[:12]}",  # unique across turns, like real ids
                        name="propose_command",
                        input={
                            "command": "uname -a",
                            "summary": "Prints the kernel name, version and architecture",
                            "parts": [
                                {"token": "uname", "meaning": "prints system information"},
                                {"token": "-a", "meaning": "all fields at once"},
                            ],
                            "risk": "read_only",
                            "expect": "One line with the OS name and kernel version",
                        },
                    )
                ],
            )
        for word in reply.text.split(" "):
            await asyncio.sleep(0)
            yield TextDelta(word + " ")
        reply.provider = self.name
        yield Done(reply, "tool_use" if reply.tool_calls else "end", Usage(100, 20))
