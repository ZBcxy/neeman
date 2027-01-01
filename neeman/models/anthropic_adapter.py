from __future__ import annotations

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


class AnthropicAdapter(BaseModelProvider):
    """Wire-format adapter for the Anthropic Messages API."""

    protocol = "anthropic"
    capabilities = ModelCapabilities(
        tool_calling=True,
        streaming=True,
        embeddings=False,
    )

    def __init__(self, client: Any) -> None:
        super().__init__(client)
        self.protocol = "anthropic"

    @staticmethod
    def build_messages(
        messages: tuple[ChatMessage, ...],
    ) -> tuple[str, list[dict[str, Any]]]:
        """Translate internal messages into Anthropic system + conversation."""
        system_messages: list[str] = []
        conversation: list[dict[str, Any]] = []
        pending_tool_results: list[dict[str, Any]] = []

        def flush_tool_results() -> None:
            if pending_tool_results:
                conversation.append({
                    "role": "user",
                    "content": list(pending_tool_results),
                })
                pending_tool_results.clear()

        for message in messages:
            if message.role == "system":
                flush_tool_results()
                if message.content:
                    system_messages.append(message.content)
                continue
            if message.role == "tool":
                pending_tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": message.tool_call_id,
                    "content": message.content or "",
                    "is_error": bool(message.tool_error),
                })
                continue
            flush_tool_results()
            if message.role == "user":
                conversation.append({
                    "role": "user",
                    "content": message.content or "",
                })
            elif message.role == "assistant":
                blocks: list[dict[str, Any]] = []
                if message.content:
                    blocks.append({"type": "text", "text": message.content})
                for call in message.tool_calls:
                    blocks.append({
                        "type": "tool_use",
                        "id": call.call_id,
                        "name": call.name,
                        "input": call.arguments,
                    })
                conversation.append({
                    "role": "assistant",
                    "content": blocks if blocks else "",
                })
            else:  # pragma: no cover - ChatMessage validates roles upstream
                raise ValueError(f"Unsupported message role: {message.role}")
        flush_tool_results()
        return "\n\n".join(system_messages), conversation

    @staticmethod
    def build_tools(tools: tuple[ToolSpec, ...]) -> list[dict[str, Any]]:
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.parameters,
            }
            for tool in tools
        ]

    def build_payload(self, request: ModelRequest) -> dict[str, Any]:
        system, conversation = self.build_messages(request.messages)
        payload: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "system": system,
            "messages": conversation,
            "temperature": request.temperature,
        }
        if request.tools:
            payload["tools"] = self.build_tools(request.tools)
        return payload

    async def generate(self, request: ModelRequest) -> ModelResponse:
        payload = self.build_payload(request)
        started = time.perf_counter()
        try:
            response = await self.client.messages.create(**payload)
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
        content_blocks = getattr(response, "content", None)
        if not isinstance(content_blocks, (list, tuple)):
            raise ModelInvalidResponseError(
                "Anthropic response did not include content blocks."
            )
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in content_blocks:
            block_type = getattr(block, "type", None)
            if block_type == "text":
                text = getattr(block, "text", None)
                if isinstance(text, str):
                    text_parts.append(text)
            elif block_type == "tool_use":
                name = getattr(block, "name", None)
                block_input = getattr(block, "input", None)
                if not isinstance(block_input, dict):
                    raise ModelInvalidResponseError(
                        f"Anthropic returned invalid tool input: {name}"
                    )
                tool_calls.append(
                    ToolCall(
                        call_id=getattr(block, "id", None),
                        name=name,
                        arguments=block_input,
                    )
                )
        content = "".join(text_parts) or None
        finish_reason = (
            "tool_calls"
            if tool_calls
            else getattr(response, "stop_reason", None) or "stop"
        )
        return ModelResponse(
            content=content,
            tool_calls=tuple(tool_calls),
            finish_reason=finish_reason,
            usage=normalize_provider_usage(
                getattr(response, "usage", None), "anthropic"
            ),
            latency_ms=latency_ms,
            model=request.model,
            protocol=self.protocol,
        )

    async def stream(self, request: ModelRequest) -> AsyncIterator[str]:
        payload = self.build_payload(request)
        try:
            async with self.client.messages.stream(**payload) as response:
                async for text in response.text_stream:
                    if text:
                        yield text
        except Exception as exc:
            raise translate_provider_error(exc, self.protocol) from exc
