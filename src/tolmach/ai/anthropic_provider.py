"""Claude adapter (official `anthropic` SDK)."""

from collections.abc import AsyncIterator
from typing import Any

import anthropic

from tolmach.ai.base import (
    Done,
    Event,
    Message,
    ProviderError,
    TextDelta,
    ToolCall,
    ToolSpec,
    Usage,
)
from tolmach.config import ANTHROPIC_MODELS

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str) -> None:
        self._client = anthropic.AsyncAnthropic(api_key=api_key)

    async def list_models(self) -> list[dict[str, str]]:
        return [{"id": m["id"], "label": m["label"]} for m in ANTHROPIC_MODELS]

    async def stream(
        self, *, model: str, system: str, messages: list[Message], tools: list[ToolSpec]
    ) -> AsyncIterator[Event]:
        request: dict[str, Any] = {
            "model": model,
            "max_tokens": 64000,
            "system": system,
            "messages": _to_api(messages),
            "tools": [
                {"name": t.name, "description": t.description, "input_schema": t.schema}
                for t in tools
            ],
            # The system prompt and tools never change, so the API can reuse them.
            "cache_control": {"type": "ephemeral"},
        }
        # Every model offered in config.py thinks adaptively when `thinking` is
        # omitted, so the parameter is left out.
        fallbacks = any(m["id"] == model and m["fallbacks"] for m in ANTHROPIC_MODELS)
        try:
            if fallbacks:
                # If a safety classifier declines the request, the API re-runs it
                # on a fallback model inside the same call (beta feature).
                manager = self._client.beta.messages.stream(
                    **request, betas=[FALLBACK_BETA], fallbacks="default"
                )
            else:
                manager = self._client.messages.stream(**request)
            async with manager as stream:
                async for text in stream.text_stream:
                    yield TextDelta(text)
                final = await stream.get_final_message()
        except anthropic.AuthenticationError:
            yield ProviderError("auth", "The Anthropic API key was rejected.")
            return
        except anthropic.RateLimitError:
            yield ProviderError("rate_limit", "Rate limit reached, try again shortly.", True)
            return
        except anthropic.BadRequestError as error:
            yield ProviderError("bad_request", str(error.message))
            return
        except anthropic.APIStatusError as error:
            yield ProviderError(
                "server", f"API error {error.status_code}", error.status_code >= 500
            )
            return
        except anthropic.APIConnectionError:
            yield ProviderError("network", "Could not reach the Anthropic API.", True)
            return

        text = "".join(b.text for b in final.content if b.type == "text")
        calls = [
            ToolCall(id=b.id, name=b.name, input=dict(b.input))
            for b in final.content
            if b.type == "tool_use"
        ]
        # Keep every block (thinking included) to send back unchanged next turn.
        raw = [b.model_dump(mode="json", exclude_none=True) for b in final.content]
        usage = Usage(
            input_tokens=final.usage.input_tokens or 0,
            output_tokens=final.usage.output_tokens or 0,
            cache_read_tokens=getattr(final.usage, "cache_read_input_tokens", 0) or 0,
        )
        reason = {"tool_use": "tool_use", "refusal": "refusal", "max_tokens": "max_tokens"}.get(
            final.stop_reason or "", "end"
        )
        detail = ""
        if reason == "refusal":
            details = getattr(final, "stop_details", None)
            detail = getattr(details, "explanation", None) or "The model declined this request."
        message = Message("assistant", text=text, tool_calls=calls, provider=self.name, raw=raw)
        yield Done(message, reason, usage, detail)


def _to_api(messages: list[Message]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "user":
            result.append({"role": "user", "content": m.text})
        elif m.role == "assistant":
            if m.provider == "anthropic" and m.raw:
                content = m.raw
            else:
                content = [{"type": "text", "text": m.text}] if m.text else []
                content += [
                    {"type": "tool_use", "id": c.id, "name": c.name, "input": c.input}
                    for c in m.tool_calls
                ]
            if content:
                result.append({"role": "assistant", "content": content})
        else:
            # All results of one assistant turn go back in a single user message.
            result.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": r.call_id,
                            "content": _dump(r.content),
                        }
                        for r in m.tool_results
                    ],
                }
            )
    return result


def _dump(content: dict[str, Any]) -> str:
    import json

    return json.dumps(content, ensure_ascii=False)
