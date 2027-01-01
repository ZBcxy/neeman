from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from neeman.tools.protocol import AssistantTurn, ToolCall


_VALID_ROLES = {"system", "user", "assistant", "tool"}
_INTERNAL_METADATA_KEYS = (
    "protected",
    "evidence",
    "approval",
    "context_summary",
    "summary_of_message_count",
    "memory_context",
)


def _validate_tool_fields(tool: Any) -> dict[str, Any]:
    if not isinstance(tool, dict):
        raise TypeError("Each tool definition must be a dictionary.")
    name = tool.get("name")
    description = tool.get("description")
    parameters = tool.get("parameters")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Tool name cannot be empty.")
    if not isinstance(description, str) or not description.strip():
        raise ValueError(f"Tool description cannot be empty: {name}")
    if not isinstance(parameters, dict):
        raise TypeError(f"Tool parameters must be a dictionary: {name}")
    try:
        Draft202012Validator.check_schema(parameters)
    except SchemaError as exc:
        raise ValueError(
            f"Invalid JSON Schema for tool '{name}': {exc.message}"
        ) from exc
    return {
        "name": name,
        "description": description,
        "parameters": parameters,
    }


def validate_tool_definitions(tools: Any) -> list[dict[str, Any]]:
    """Validate tool definition dictionaries using the legacy public contract."""
    if not isinstance(tools, list):
        raise TypeError("Tools must be a list.")
    normalized: list[dict[str, Any]] = []
    names: set[str] = set()
    for tool in tools:
        if not isinstance(tool, dict):
            raise TypeError("Each tool definition must be a dictionary.")
        name = tool.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Tool name cannot be empty.")
        if name in names:
            raise ValueError(f"Duplicate tool definition: {name}")
        normalized.append(_validate_tool_fields(tool))
        names.add(name)
    return normalized


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]

    def __post_init__(self) -> None:
        validated = _validate_tool_fields(
            {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            }
        )
        object.__setattr__(self, "parameters", validated["parameters"])

    @classmethod
    def from_definition(cls, tool: Mapping[str, Any]) -> "ToolSpec":
        if not isinstance(tool, Mapping):
            raise TypeError("Each tool definition must be a dictionary.")
        validated = _validate_tool_fields(dict(tool))
        return cls(
            name=validated["name"],
            description=validated["description"],
            parameters=validated["parameters"],
        )

    def to_definition(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


def _coerce_tool_call(item: Any) -> ToolCall:
    if isinstance(item, ToolCall):
        return item
    if isinstance(item, Mapping):
        if "call_id" in item:
            return ToolCall.from_dict(dict(item))
        if "id" in item and "function" in item:
            function = item["function"]
            arguments = function.get("arguments", {}) if isinstance(function, Mapping) else {}
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments or "{}")
                except json.JSONDecodeError as exc:
                    raise ValueError("Tool arguments must be valid JSON.") from exc
            if not isinstance(arguments, dict):
                raise TypeError("Tool arguments must be a dictionary.")
            return ToolCall(
                call_id=item["id"],
                name=function["name"],
                arguments=arguments,
            )
    raise TypeError("Tool calls must be ToolCall objects or dictionaries.")


@dataclass
class ChatMessage:
    """Protocol-neutral chat message with internal metadata kept separate.

    ``content``, ``tool_calls``, ``tool_call_id`` and ``tool_error`` map to
    provider wire formats. ``metadata`` holds runtime-only annotations such as
    ``protected``, ``evidence`` or context markers and is never sent to a
    provider adapter.
    """

    role: str
    content: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    tool_error: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.role, str) or self.role not in _VALID_ROLES:
            raise ValueError(f"Invalid chat message role: {self.role}")
        if self.content is not None and not isinstance(self.content, str):
            raise TypeError("Chat message content must be a string or None.")
        if not isinstance(self.tool_calls, tuple):
            self.tool_calls = tuple(self.tool_calls)
        if not all(isinstance(call, ToolCall) for call in self.tool_calls):
            raise TypeError("Every tool call must be a ToolCall instance.")
        if self.role == "tool":
            if not isinstance(self.tool_call_id, str) or not self.tool_call_id.strip():
                raise ValueError("Tool messages require a non-empty tool_call_id.")
        elif self.tool_call_id is not None and (
            not isinstance(self.tool_call_id, str) or not self.tool_call_id.strip()
        ):
            raise ValueError("tool_call_id must be a non-empty string or None.")
        if not isinstance(self.tool_error, bool):
            raise TypeError("tool_error must be a boolean.")
        if not isinstance(self.metadata, dict):
            raise TypeError("metadata must be a dictionary.")
        self.metadata = dict(self.metadata)

    @classmethod
    def from_any(cls, message: "ChatMessage | Mapping[str, Any]") -> "ChatMessage":
        if isinstance(message, cls):
            return message
        if not isinstance(message, Mapping):
            raise TypeError("Messages must be ChatMessage objects or dictionaries.")
        role = message.get("role")
        content = message.get("content")
        metadata: dict[str, Any] = {}
        raw_metadata = message.get("metadata")
        if raw_metadata is not None:
            if not isinstance(raw_metadata, Mapping):
                raise TypeError("Message metadata must be a dictionary.")
            metadata.update(raw_metadata)
        for key in _INTERNAL_METADATA_KEYS:
            if key in message:
                metadata[key] = message[key]
        tool_calls = message.get("tool_calls") or ()
        if not isinstance(tool_calls, Sequence) or isinstance(tool_calls, (str, bytes)):
            raise TypeError("tool_calls must be a sequence.")
        return cls(
            role=role,
            content=content,
            tool_calls=tuple(_coerce_tool_call(item) for item in tool_calls),
            tool_call_id=message.get("tool_call_id"),
            tool_error=bool(message.get("tool_error", False)),
            metadata=metadata,
        )

    def to_prompt_dict(self) -> dict[str, Any]:
        """Return a wire-neutral, metadata-free representation for prompts."""
        data: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.tool_calls:
            data["tool_calls"] = [call.to_dict() for call in self.tool_calls]
        if self.tool_call_id is not None:
            data["tool_call_id"] = self.tool_call_id
        return data

    def to_dict(self) -> dict[str, Any]:
        data = self.to_prompt_dict()
        if self.tool_error:
            data["tool_error"] = True
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        return data


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_creation_tokens: int | None = None
    total_tokens: int | None = None

    def __post_init__(self) -> None:
        for name in (
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_creation_tokens",
            "total_tokens",
        ):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 0
            ):
                raise ValueError(f"{name} must be a non-negative integer or None.")

    def to_dict(self) -> dict[str, int]:
        data: dict[str, int] = {}
        for name in (
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_creation_tokens",
            "total_tokens",
        ):
            value = getattr(self, name)
            if value is not None:
                data[name] = value
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TokenUsage":
        if not isinstance(data, Mapping):
            raise TypeError("usage must be a dictionary.")
        return cls(**{
            key: value
            for key, value in data.items()
            if key in {
                "input_tokens",
                "output_tokens",
                "cache_read_tokens",
                "cache_creation_tokens",
                "total_tokens",
            }
        })

    def __bool__(self) -> bool:
        return bool(self.to_dict())


def normalize_provider_usage(usage: Any, protocol: str) -> TokenUsage:
    """Normalize provider-reported usage without estimating missing values."""
    if usage is None:
        return TokenUsage()
    if protocol in {"openai", "openai-compatible"}:
        prompt = getattr(usage, "prompt_tokens", None)
        completion = getattr(usage, "completion_tokens", None)
        details = getattr(usage, "prompt_tokens_details", None)
        cached = getattr(details, "cached_tokens", None)
        cache_created = None
    else:
        prompt = getattr(usage, "input_tokens", None)
        completion = getattr(usage, "output_tokens", None)
        cached = getattr(usage, "cache_read_input_tokens", None)
        cache_created = getattr(usage, "cache_creation_input_tokens", None)
    result: dict[str, int] = {}
    for key, value in (
        ("input_tokens", prompt),
        ("output_tokens", completion),
        ("cache_read_tokens", cached),
        ("cache_creation_tokens", cache_created),
    ):
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            result[key] = value
    if protocol not in {"openai", "openai-compatible"} and "input_tokens" in result:
        result["input_tokens"] += result.get("cache_read_tokens", 0)
        result["input_tokens"] += result.get("cache_creation_tokens", 0)
    if "input_tokens" in result and "output_tokens" in result:
        result["total_tokens"] = result["input_tokens"] + result["output_tokens"]
    return TokenUsage.from_dict(result)


@dataclass(frozen=True)
class ModelCapabilities:
    tool_calling: bool = True
    streaming: bool = True
    embeddings: bool = False

    def to_dict(self) -> dict[str, bool]:
        return {
            "tool_calling": self.tool_calling,
            "streaming": self.streaming,
            "embeddings": self.embeddings,
        }


@dataclass(frozen=True)
class ModelInfo:
    protocol: str
    model: str
    base_url: str | None = None
    capabilities: ModelCapabilities = field(default_factory=ModelCapabilities)

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol": self.protocol,
            "model": self.model,
            "base_url": self.base_url,
            "capabilities": self.capabilities.to_dict(),
        }


@dataclass
class ModelRequest:
    messages: tuple[ChatMessage, ...]
    tools: tuple[ToolSpec, ...] = ()
    max_tokens: int | None = None
    temperature: float | None = None
    model: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.messages, Sequence) or isinstance(self.messages, (str, bytes)):
            raise TypeError("messages must be a sequence of ChatMessage objects.")
        self.messages = tuple(
            ChatMessage.from_any(message) for message in self.messages
        )
        if not isinstance(self.tools, Sequence) or isinstance(self.tools, (str, bytes)):
            raise TypeError("tools must be a sequence of ToolSpec objects.")
        normalized_tools: list[ToolSpec] = []
        names: set[str] = set()
        for tool in self.tools:
            spec = tool if isinstance(tool, ToolSpec) else ToolSpec.from_definition(tool)
            if spec.name in names:
                raise ValueError(f"Duplicate tool definition: {spec.name}")
            names.add(spec.name)
            normalized_tools.append(spec)
        self.tools = tuple(normalized_tools)
        if self.max_tokens is not None and (
            isinstance(self.max_tokens, bool)
            or not isinstance(self.max_tokens, int)
            or self.max_tokens <= 0
        ):
            raise ValueError("max_tokens must be a positive integer.")
        if self.temperature is not None:
            if (
                isinstance(self.temperature, bool)
                or not isinstance(self.temperature, (int, float))
                or not math.isfinite(float(self.temperature))
                or not 0 <= float(self.temperature) <= 2
            ):
                raise ValueError(
                    "temperature must be a finite number between 0 and 2."
                )
            self.temperature = float(self.temperature)
        if self.model is not None and (
            not isinstance(self.model, str) or not self.model.strip()
        ):
            raise ValueError("model must be a non-empty string or None.")


@dataclass
class ModelResponse:
    content: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str = "stop"
    usage: TokenUsage = field(default_factory=TokenUsage)
    latency_ms: float | None = None
    model: str | None = None
    protocol: str | None = None

    def __post_init__(self) -> None:
        if self.content is not None and not isinstance(self.content, str):
            raise TypeError("Model response content must be a string or None.")
        if not isinstance(self.tool_calls, tuple):
            self.tool_calls = tuple(self.tool_calls)
        if not all(isinstance(call, ToolCall) for call in self.tool_calls):
            raise TypeError("Every tool call must be a ToolCall instance.")
        if not isinstance(self.finish_reason, str) or not self.finish_reason:
            raise ValueError("Finish reason cannot be empty.")
        if not isinstance(self.usage, TokenUsage):
            self.usage = TokenUsage.from_dict(self.usage)

    @property
    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)

    def to_assistant_turn(self) -> AssistantTurn:
        return AssistantTurn(
            content=self.content,
            tool_calls=list(self.tool_calls),
            finish_reason=self.finish_reason,
            usage=self.usage.to_dict(),
            latency_ms=self.latency_ms,
        )
