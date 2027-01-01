from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any

from neeman.models.errors import (
    ModelInvalidResponseError,
    translate_provider_error,
)
from neeman.models.provider import BaseModelProvider
from neeman.models.types import (
    ChatMessage,
    ModelCapabilities,
    ModelRequest,
    ModelResponse,
    ToolSpec,
    normalize_provider_usage,
)
from neeman.tools.protocol import ToolCall


class OpenAICompatibleAdapter(BaseModelProvider):
    """Wire-format adapter for OpenAI-compatible Chat Completions APIs."""

    protocol = "openai-compatible"
    capabilities = ModelCapabilities(
        tool_calling=True,
        streaming=True,
        embeddings=True,
    )

    def __init__(self, client: Any, *, protocol: str = "openai-compatible") -> None:
        super().__init__(client)
        self.protocol = protocol

    @staticmethod
    def build_messages(messages: tuple[ChatMessage, ...]) -> list[dict[str, Any]]:
        """Translate internal messages to OpenAI wire format without metadata."""
        payload: list[dict[str, Any]] = []
        for message in messages:
            if message.role == "system":
                payload.append({
                    "role": "system",
                    "content": message.content or "",
                })
            elif message.role == "user":
                payload.append({
                    "role": "user",
                    "content": message.content or "",
                })
            elif message.role == "assistant":
                entry: dict[str, Any] = {
                    "role": "assistant",
                    "content": message.content,
                }
                if message.tool_calls:
                    entry["tool_calls"] = [
                        {
                            "id": call.call_id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                "arguments": json.dumps(
                                    call.arguments, ensure_ascii=False
                                ),
                            },
                        }
                        for call in message.tool_calls
                    ]
                payload.append(entry)
            elif message.role == "tool":
                payload.append({
                    "role": "tool",
                    "tool_call_id": message.tool_call_id,
                    "content": message.content or "",
                })
            else:  # pragma: no cover - ChatMessage validates roles upstream
                raise ValueError(f"Unsupported message role: {message.role}")
        return payload

    @staticmethod
    def build_tools(tools: tuple[ToolSpec, ...]) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in tools
        ]

    def build_payload(
        self,
        request: ModelRequest,
        *,
        stream: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": self.build_messages(request.messages),
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
        }
        if request.tools:
            payload["tools"] = self.build_tools(request.tools)
            payload["tool_choice"] = "auto"
        if stream:
            payload["stream"] = True
        return payload

    async def generate(self, request: ModelRequest) -> ModelResponse:
        payload = self.build_payload(request)
        started = time.perf_counter()
        try:
            response = await self.client.chat.completions.create(**payload)
        except Exception as exc:
            raise translate_provider_error(exc, self.protocol) from exc
        latency_ms = (time.perf_counter() - started) * 1000.0
        return self._parse_response(response, request, latency_ms)

    def _parse_response(
        self,
        response: Any,
        request: ModelRequest,
        latency_ms: float,
    ) -> ModelResponse:
        choices = getattr(response, "choices", None)
        if not choices:
            raise ModelInvalidResponseError("Model returned no response choices.")
        choice = choices[0]
        message = getattr(choice, "message", None)
        if message is None:
            raise ModelInvalidResponseError("Model response choice has no message.")
        content = getattr(message, "content", None)
        tool_calls: list[ToolCall] = []
        for item in getattr(message, "tool_calls", None) or []:
            function = getattr(item, "function", None)
            if function is None:
                raise ModelInvalidResponseError("Tool call is missing function data.")
            name = getattr(function, "name", None)
            raw_arguments = getattr(function, "arguments", None) or "{}"
            try:
                arguments = json.loads(raw_arguments)
            except (json.JSONDecodeError, TypeError) as exc:
                raise ModelInvalidResponseError(
                    "Model returned invalid JSON arguments "
                    f"for tool '{name}': {exc}"
                ) from exc
            if not isinstance(arguments, dict):
                raise ModelInvalidResponseError(
                    f"Tool arguments must be a JSON object: {name}"
                )
            tool_calls.append(
                ToolCall(
                    call_id=getattr(item, "id", None),
                    name=name,
                    arguments=arguments,
                )
            )
        finish_reason = getattr(choice, "finish_reason", None) or "stop"
        return ModelResponse(
            content=content,
            tool_calls=tuple(tool_calls),
            finish_reason=finish_reason,
            usage=normalize_provider_usage(getattr(response, "usage", None), "openai"),
            latency_ms=latency_ms,
            model=request.model,
            protocol=self.protocol,
        )

    async def stream(self, request: ModelRequest) -> AsyncIterator[str]:
        payload = self.build_payload(request, stream=True)
        try:
            response = await self.client.chat.completions.create(**payload)
            async for chunk in response:
                choices = getattr(chunk, "choices", None)
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                content = getattr(delta, "content", None) if delta is not None else None
                if isinstance(content, str) and content:
                    yield content
        except Exception as exc:
            raise translate_provider_error(exc, self.protocol) from exc
