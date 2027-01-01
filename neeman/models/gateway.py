from __future__ import annotations

import os
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

from anthropic import AsyncAnthropic
from openai import AsyncOpenAI

from neeman.config.paths import PathManager
from neeman.config.secrets import SecretManager
from neeman.config.settings import ModelSettings
from neeman.models.anthropic_adapter import AnthropicAdapter
from neeman.models.openai_compat import OpenAICompatibleAdapter
from neeman.models.provider import ModelProvider
from neeman.models.types import (
    ChatMessage,
    ModelCapabilities,
    ModelInfo,
    ModelRequest,
    ModelResponse,
    ToolSpec,
    normalize_provider_usage,
    validate_tool_definitions,
)
from neeman.tools.protocol import AssistantTurn


class ModelGateway:
    """NE'EMAN 通用模型网关（门面层）。

    模型身份与接口协议分离：
    - 模型名称由用户指定。
    - Base URL 由用户指定。
    - API Key 由用户指定。
    - Protocol 决定请求和响应格式（由对应 Provider 适配器实现）。

    职责边界：
    - Gateway 负责配置/凭据解析、适配器选择、统一错误、默认参数与兼容接口。
    - Provider 适配器负责线协议翻译、工具定义转换、响应解析与用量归一化。
    - 内部消息使用协议无关的 ``ChatMessage``，内部元数据不会透传给模型服务。
    """

    SUPPORTED_PROTOCOLS = {
        "openai-compatible",
        "anthropic",
    }

    # Unified provider selector: NEEMAN_PROVIDER maps a familiar provider name
    # to its wire protocol (and default base URL for well-known vendors).
    SUPPORTED_PROVIDERS = {
        "deepseek": "openai-compatible",
        "openai": "openai-compatible",
        "openai-compatible": "openai-compatible",
        "anthropic": "anthropic",
        "claude": "anthropic",
    }

    PROVIDER_DEFAULT_BASE_URLS = {
        "deepseek": "https://api.deepseek.com/v1",
        "openai": "https://api.openai.com/v1",
    }

    LEGACY_API_KEYS = (
        "OPENAI_API_KEY",
        "DEEPSEEK_API_KEY",
        "ANTHROPIC_API_KEY",
    )

    # Legacy credentials are bound to a compatible protocol; a key for one
    # vendor/protocol is never used to authenticate requests for another.
    LEGACY_API_KEYS_BY_PROTOCOL = {
        "openai-compatible": ("OPENAI_API_KEY", "DEEPSEEK_API_KEY"),
        "anthropic": ("ANTHROPIC_API_KEY",),
    }

    def __init__(
        self,
        settings: ModelSettings | None = None,
        secret_manager: SecretManager | None = None,
        client: Any | None = None,
    ):
        if settings is None:
            settings = ModelSettings()

        if not isinstance(settings, ModelSettings):
            raise TypeError(
                "settings must be a ModelSettings instance."
            )

        self.settings = settings

        self.secret_manager = secret_manager or SecretManager(
            env_file=PathManager().env_file
        )

        # Unified style: NEEMAN_PROVIDER selects provider/protocol together.
        # Legacy style: NEEMAN_PROTOCOL (or settings.protocol) selects the
        # wire protocol directly.
        raw_provider = os.getenv("NEEMAN_PROVIDER")
        provider = (
            raw_provider.strip().lower().replace("_", "-")
            if raw_provider and raw_provider.strip()
            else None
        )
        if provider is not None:
            if provider not in self.SUPPORTED_PROVIDERS:
                raise ValueError(
                    f"Unsupported model provider: {provider}"
                )
            protocol = self.SUPPORTED_PROVIDERS[provider]
        else:
            protocol = (
                os.getenv("NEEMAN_PROTOCOL")
                or getattr(settings, "protocol", None)
                or "openai-compatible"
            ).strip().lower()

        if protocol not in self.SUPPORTED_PROTOCOLS:
            raise ValueError(
                f"Unsupported model protocol: {protocol}"
            )
        self.provider = provider
        # Protocol determines API behavior, not model vendor.
        self.protocol = protocol

        self.model = (
            os.getenv("NEEMAN_MODEL")
            or settings.model
        ).strip()

        self.temperature = settings.temperature
        self.max_tokens = settings.max_tokens
        self.timeout = float(settings.timeout)

        self.base_url = (
            os.getenv("NEEMAN_BASE_URL")
            or getattr(settings, "base_url", None)
            or (
                self.PROVIDER_DEFAULT_BASE_URLS.get(provider)
                if provider is not None
                else None
            )
        )

        if client is None:
            client = self._create_client()
        self.client = client
        self._adapter = self._build_adapter(client)

    def _resolve_api_key(self) -> str:
        # Unified API key takes priority.
        api_key = self.secret_manager.get_secret("NEEMAN_API_KEY")

        # Backward compatibility: legacy keys supply credentials only for
        # protocols they are compatible with. They never select protocol.
        protocol = (self.protocol or "").strip().lower()
        if not api_key:
            for key_name in self.LEGACY_API_KEYS_BY_PROTOCOL.get(protocol, ()):
                api_key = self.secret_manager.get_secret(key_name)
                if api_key:
                    break

        if not api_key:
            raise ValueError(
                "Required secret is missing: "
                "NEEMAN_API_KEY "
                "(or a legacy provider-specific key)"
            )
        return api_key

    def _create_client(self) -> Any:
        api_key = self._resolve_api_key()

        if self.protocol == "anthropic":
            return AsyncAnthropic(
                api_key=api_key,
                base_url=self.base_url,
                timeout=self.timeout,
                max_retries=2,
            )

        if not self.base_url:
            raise ValueError(
                "Model base URL is required. "
                "Set NEEMAN_BASE_URL or model.base_url."
            )

        return AsyncOpenAI(
            api_key=api_key,
            base_url=self.base_url,
            timeout=self.timeout,
            max_retries=2,
        )

    def _build_adapter(self, client: Any) -> ModelProvider:
        if self.protocol == "anthropic":
            return AnthropicAdapter(client)
        if self.protocol == "openai-compatible":
            return OpenAICompatibleAdapter(client, protocol=self.protocol)
        raise RuntimeError("Invalid model protocol.")

    def _get_adapter(self) -> ModelProvider:
        adapter = getattr(self, "_adapter", None)
        client = getattr(self, "client", None)
        if adapter is not None and getattr(adapter, "client", None) is client:
            return adapter
        protocol = getattr(self, "protocol", None)
        if protocol not in self.SUPPORTED_PROTOCOLS:
            raise RuntimeError("Invalid model protocol.")
        adapter = self._build_adapter(client)
        self._adapter = adapter
        return adapter

    def _prepare_request(self, request: ModelRequest) -> ModelRequest:
        max_tokens = self._resolve_max_tokens(request.max_tokens)
        temperature = (
            request.temperature
            if request.temperature is not None
            else float(getattr(self, "temperature", 0.7))
        )
        model = request.model or getattr(self, "model", None)
        if not isinstance(model, str) or not model.strip():
            raise ValueError("Model name cannot be empty.")
        return replace(
            request,
            max_tokens=max_tokens,
            temperature=temperature,
            model=model,
        )

    def get_model_info(self) -> dict:
        adapter = getattr(self, "_adapter", None)
        capabilities = getattr(adapter, "capabilities", None)
        if not isinstance(capabilities, ModelCapabilities):
            capabilities = ModelCapabilities(
                tool_calling=True,
                streaming=True,
                embeddings=self.protocol == "openai-compatible",
            )
        info = ModelInfo(
            protocol=self.protocol,
            model=self.model,
            base_url=getattr(self, "base_url", None),
            capabilities=capabilities,
        )
        data = info.to_dict()
        data["provider"] = getattr(self, "provider", None)
        return data

    async def generate(self, request: ModelRequest) -> ModelResponse:
        """Canonical gateway entry point: provider-neutral request/response."""
        if not isinstance(request, ModelRequest):
            raise TypeError("generate expects a ModelRequest instance.")
        prepared = self._prepare_request(request)
        return await self._get_adapter().generate(prepared)

    async def generate_turn(
        self,
        messages: list[Any],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
    ) -> AssistantTurn:
        """Compatibility projection used by the Runtime and test doubles."""
        max_tokens = self._resolve_max_tokens(max_tokens)
        normalized_tools = self._validate_tool_definitions(
            [] if tools is None else tools
        )
        normalized_messages = self._normalize_messages(messages)
        request = ModelRequest(
            messages=normalized_messages,
            tools=tuple(
                ToolSpec.from_definition(tool) for tool in normalized_tools
            ),
            max_tokens=max_tokens,
        )
        response = await self.generate(request)
        return response.to_assistant_turn()

    async def generate_with_usage(
        self,
        messages: list[Any],
        max_tokens: int | None = None,
    ) -> "AssistantTurn":
        """Non-streaming text generation that preserves provider usage metadata."""
        turn = await self.generate_turn(
            messages=messages,
            tools=None,
            max_tokens=max_tokens,
        )
        return AssistantTurn(
            content=turn.content or "",
            tool_calls=[],
            finish_reason=turn.finish_reason,
            usage=turn.usage,
            latency_ms=turn.latency_ms,
        )

    async def stream(
        self,
        messages: list[Any],
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        """Text-only streaming compatibility API."""
        max_tokens = self._resolve_max_tokens(max_tokens)
        request = ModelRequest(
            messages=self._normalize_messages(messages),
            max_tokens=max_tokens,
        )
        prepared = self._prepare_request(request)
        async for text in self._get_adapter().stream(prepared):
            yield text

    async def generate_text(
        self,
        messages: list[Any],
        max_tokens: int | None = None,
    ) -> str:
        """Text-only generation returning concatenated content."""
        parts: list[str] = []
        async for text in self.stream(messages, max_tokens):
            parts.append(text)
        return "".join(parts)

    @staticmethod
    def _normalize_messages(messages: list[Any]) -> tuple[ChatMessage, ...]:
        if not isinstance(messages, (list, tuple)):
            raise TypeError("messages must be a list of messages.")
        return tuple(ChatMessage.from_any(message) for message in messages)

    @staticmethod
    def _normalize_usage(usage: Any, protocol: str) -> dict[str, int]:
        """Normalize provider-reported usage without estimating missing values."""
        return normalize_provider_usage(usage, protocol).to_dict()

    def _resolve_max_tokens(self, value: int | None) -> int:
        resolved = (
            getattr(self, "max_tokens", None)
            if value is None
            else value
        )

        if (
            isinstance(resolved, bool)
            or not isinstance(resolved, int)
            or resolved <= 0
        ):
            raise ValueError(
                "max_tokens must be a positive integer."
            )

        return resolved

    @staticmethod
    def _validate_tool_definitions(
        tools: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        return validate_tool_definitions(tools)

    async def close(self) -> None:
        try:
            adapter = getattr(self, "_adapter", None)
            if adapter is not None and hasattr(adapter, "close"):
                await adapter.close()
                return
            client = getattr(self, "client", None)
            close = getattr(client, "close", None)
            if callable(close):
                result = close()
                if hasattr(result, "__await__"):
                    await result
        except RuntimeError as exc:
            # Background application tasks may use a short-lived event loop;
            # closing its already-dead transport from another loop is safe to
            # treat as already closed.
            if "event loop is closed" not in str(exc).lower():
                raise
