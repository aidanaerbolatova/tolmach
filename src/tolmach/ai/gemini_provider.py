"""Gemini adapter (official `google-genai` SDK)."""

import uuid
from collections.abc import AsyncIterator
from typing import Any

from google import genai
from google.genai import errors, types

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


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str) -> None:
        self._client = genai.Client(api_key=api_key)

    async def list_models(self) -> list[dict[str, str]]:
        """Model names change often, so they are read from the API, not hardcoded."""
        models = []
        async for model in await self._client.aio.models.list():
            actions = getattr(model, "supported_actions", None) or []
            name = (model.name or "").removeprefix("models/")
            if name.startswith("gemini") and (not actions or "generateContent" in actions):
                models.append({"id": name, "label": model.display_name or name})
        return models

    async def stream(
        self, *, model: str, system: str, messages: list[Message], tools: list[ToolSpec]
    ) -> AsyncIterator[Event]:
        if not model:
            yield ProviderError("config", "Choose a Gemini model in Settings first.")
            return
        config = types.GenerateContentConfig(
            system_instruction=system,
            tools=[
                types.Tool(
                    function_declarations=[
                        types.FunctionDeclaration(
                            name=t.name, description=t.description, parameters_json_schema=t.schema
                        )
                        for t in tools
                    ]
                )
            ],
            # We run tools ourselves (after the user clicks), never automatically.
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        parts: list[types.Part] = []
        usage = Usage()
        try:
            stream = await self._client.aio.models.generate_content_stream(
                model=model, contents=_to_api(messages), config=config
            )
            async for chunk in stream:
                meta = chunk.usage_metadata
                if meta:
                    usage = Usage(
                        input_tokens=meta.prompt_token_count or 0,
                        output_tokens=(meta.candidates_token_count or 0)
                        + (meta.thoughts_token_count or 0),
                        cache_read_tokens=meta.cached_content_token_count or 0,
                    )
                if not chunk.candidates or not chunk.candidates[0].content:
                    continue
                for part in chunk.candidates[0].content.parts or []:
                    parts.append(part)
                    if part.text and not part.thought:
                        yield TextDelta(part.text)
        except errors.ClientError as error:
            code = getattr(error, "code", 0)
            if code in (401, 403):
                yield ProviderError("auth", "The Gemini API key was rejected.")
            elif code == 429:
                yield ProviderError("rate_limit", "Rate limit reached, try again shortly.", True)
            else:
                yield ProviderError("bad_request", getattr(error, "message", None) or str(error))
            return
        except errors.ServerError:
            yield ProviderError("server", "The Gemini API is unavailable.", True)
            return
        except errors.APIError as error:
            yield ProviderError("network", str(error), True)
            return

        text = "".join(p.text for p in parts if p.text and not p.thought)
        calls = [
            ToolCall(
                id=p.function_call.id or uuid.uuid4().hex,
                name=p.function_call.name or "",
                input=dict(p.function_call.args or {}),
            )
            for p in parts
            if p.function_call
        ]
        # Parts carry thought signatures that Gemini wants back verbatim.
        raw = [p.model_dump(mode="json", exclude_none=True) for p in parts]
        message = Message("assistant", text=text, tool_calls=calls, provider=self.name, raw=raw)
        yield Done(message, "tool_use" if calls else "end", usage)


def _to_api(messages: list[Message]) -> list[types.Content]:
    result: list[types.Content] = []
    for m in messages:
        if m.role == "user":
            result.append(types.Content(role="user", parts=[types.Part(text=m.text)]))
        elif m.role == "assistant":
            if m.provider == "gemini" and m.raw:
                parts = [types.Part.model_validate(p) for p in m.raw]
            else:
                parts = [types.Part(text=m.text)] if m.text else []
                parts += [
                    types.Part(function_call=types.FunctionCall(name=c.name, args=c.input))
                    for c in m.tool_calls
                ]
            if parts:
                result.append(types.Content(role="model", parts=parts))
        else:
            result.append(
                types.Content(
                    role="user",
                    parts=[
                        types.Part(
                            function_response=types.FunctionResponse(
                                name=r.name, response=_as_response(r.content)
                            )
                        )
                        for r in m.tool_results
                    ],
                )
            )
    return result


def _as_response(content: dict[str, Any]) -> dict[str, Any]:
    return {"result": content}
