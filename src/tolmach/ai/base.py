"""Provider-neutral types. The orchestrator only ever sees these, so adding a
model vendor means writing one adapter and nothing else."""

from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class ToolResult:
    call_id: str
    name: str
    content: dict[str, Any]


@dataclass
class Message:
    role: str  # 'user' | 'assistant' | 'tool'
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[ToolResult] = field(default_factory=list)
    # Opaque provider payload (e.g. Claude thinking blocks, Gemini thought
    # signatures) that must go back to the same provider unchanged.
    provider: str | None = None
    raw: Any = None

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "Message":
        return cls(
            role=data["role"],
            text=data.get("text", ""),
            tool_calls=[ToolCall(**c) for c in data.get("tool_calls", [])],
            tool_results=[ToolResult(**r) for r in data.get("tool_results", [])],
            provider=data.get("provider"),
            raw=data.get("raw"),
        )


@dataclass
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]  # JSON Schema of the input


# --- stream events ---------------------------------------------------------


@dataclass
class TextDelta:
    text: str


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0


@dataclass
class Done:
    """Final event of a successful stream: the complete assistant message."""

    message: Message
    stop_reason: str  # 'end' | 'tool_use' | 'refusal' | 'max_tokens'
    usage: Usage
    detail: str = ""


@dataclass
class ProviderError:
    kind: str  # 'auth' | 'rate_limit' | 'network' | 'bad_request' | 'server' | 'config'
    message: str
    retryable: bool = False


Event = TextDelta | Done | ProviderError


class Provider(Protocol):
    name: str

    def stream(
        self, *, model: str, system: str, messages: list[Message], tools: list[ToolSpec]
    ) -> AsyncIterator[Event]: ...

    async def list_models(self) -> list[dict[str, str]]: ...
