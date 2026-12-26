
import json
import os
from collections.abc import AsyncIterator
from typing import Any

from openai import AsyncOpenAI
from anthropic import AsyncAnthropic
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from aether.config.paths import PathManager
from aether.config.settings import ModelSettings
from aether.config.secrets import SecretManager
from aether.tools.protocol import AssistantTurn, ToolCall
from aether.models.capabilities import (
    CapabilityError,
    build_capability_report,
    require_capability as _require_capability,
)


class ModelGateway:
    """Aether 统一模型网关。

    支持 OpenAI-compatible 与 Anthropic 协议适配器，不绑定具体模型厂商。
    将不同提供商的工具调用响应转换为 AssistantTurn。
    """

    def __init__(
        self,
        settings: ModelSettings | None = None,
        secret_manager: SecretManager | None = None,
    ):
        if settings is None:
            settings = ModelSettings()
        if not isinstance(settings, ModelSettings):
            raise TypeError("settings must be a ModelSettings instance.")

        self.settings = settings
        self.secret_manager = secret_manager or SecretManager(
            env_file=PathManager().env_file
        )

        # Adapter selection is protocol-driven. Legacy provider names remain
        # accepted as aliases for backwards compatibility.
        configured_adapter = (
            os.getenv("AETHER_ADAPTER")
            or os.getenv("AETHER_PROVIDER")
            or settings.adapter
            or settings.provider
            or "openai_compatible"
        ).strip().lower()
        legacy_provider_env = {
            "openai": (
                "OPENAI_API_KEY",
                "OPENAI_MODEL",
                "OPENAI_BASE_URL",
            ),
            "deepseek": (
                "DEEPSEEK_API_KEY",
                "DEEPSEEK_MODEL",
                "DEEPSEEK_BASE_URL",
            ),
            "anthropic": (
                "ANTHROPIC_API_KEY",
                "ANTHROPIC_MODEL",
                "ANTHROPIC_BASE_URL",
            ),
        }
        adapter_aliases = {
            "openai": "openai_compatible",
            "deepseek": "openai_compatible",
        }
        self.provider = configured_adapter
        self.adapter = adapter_aliases.get(
            configured_adapter,
            configured_adapter,
        )
        if self.adapter not in {"openai_compatible", "anthropic"}:
            raise ValueError(
                f"Unsupported model adapter: {self.adapter}. "
                "Supported adapters: openai_compatible, anthropic."
            )

        self.temperature = settings.temperature
        self.max_tokens = settings.max_tokens
        self.timeout = float(settings.timeout)

        legacy_names = legacy_provider_env.get(
            configured_adapter,
            (
                legacy_provider_env["openai"]
                if configured_adapter == "openai_compatible"
                else ()
            ),
        )
        legacy_key_name = legacy_names[0] if legacy_names else None
        legacy_model_name = legacy_names[1] if legacy_names else None
        legacy_base_url_name = legacy_names[2] if legacy_names else None

        api_key = self.secret_manager.get_secret("AETHER_API_KEY")
        if not api_key and legacy_key_name:
            api_key = self.secret_manager.get_secret(legacy_key_name)

        self.model = (
            os.getenv("AETHER_MODEL")
            or (
                os.getenv(legacy_model_name)
                if legacy_model_name
                else None
            )
            or settings.model
        )

        base_url = os.getenv("AETHER_BASE_URL")
        if not base_url and legacy_base_url_name:
            base_url = os.getenv(legacy_base_url_name)
        if not base_url and (
            settings.provider == configured_adapter
            or settings.adapter == configured_adapter
        ):
            base_url = settings.base_url

        # Keep the historical DeepSeek endpoint default for old configs.
        if configured_adapter == "deepseek" and not base_url:
            base_url = "https://api.deepseek.com"

        if self.adapter == "anthropic":
            if not api_key:
                raise ValueError(
                    "Required secret is missing: AETHER_API_KEY "
                    "or ANTHROPIC_API_KEY"
                )
            self.client = AsyncAnthropic(
                api_key=api_key,
                base_url=base_url,
                timeout=self.timeout,
                max_retries=2,
            )
        else:
            # Local OpenAI-compatible servers may intentionally run without
            # authentication. The SDK requires a non-empty key, so use a
            # non-secret sentinel only when a custom endpoint is configured.
            if not api_key and not base_url:
                raise ValueError(
                    "AETHER_API_KEY or a custom AETHER_BASE_URL is required "
                    "for the openai_compatible adapter."
                )
            self.client = AsyncOpenAI(
                api_key=api_key or "aether-local-no-auth",
                base_url=base_url,
                timeout=self.timeout,
                max_retries=2,
            )

        strict_env = os.getenv("AETHER_STRICT_CAPABILITIES")
        if strict_env is None:
            strict_capabilities = settings.strict_capabilities
        elif strict_env.strip().lower() in {"1", "true", "yes", "on"}:
            strict_capabilities = True
        elif strict_env.strip().lower() in {"0", "false", "no", "off"}:
            strict_capabilities = False
        else:
            raise ValueError(
                "AETHER_STRICT_CAPABILITIES must be a boolean value."
            )
        self.capability_report = build_capability_report(
            adapter=self.adapter,
            model=self.model,
            overrides=settings.capabilities,
            strict=strict_capabilities,
        )

    def get_model_info(self) -> dict:
        return {
            "provider": self.provider,
            "adapter": self.adapter,
            "model": self.model,
        }

    def get_capabilities(self) -> dict:
        """Return protocol support and model declarations without overstating certainty."""
        return self.capability_report.as_dict()

    def require_capability(self, capability: str) -> None:
        _require_capability(self.capability_report, capability)

    def _mark_capability_verified(self, capability: str) -> None:
        self.capability_report.mark_verified(capability)

    async def stream(
        self,
        messages: list[dict],
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:

        max_tokens = self._resolve_max_tokens(max_tokens)
        self.require_capability("streaming")

        if self.adapter == "openai_compatible":
            async for text in self._stream_openai(
                messages, max_tokens
            ):
                yield text
            self._mark_capability_verified("streaming")

        elif self.adapter == "anthropic":
            async for text in self._stream_anthropic(
                messages, max_tokens
            ):
                yield text
            self._mark_capability_verified("streaming")

        else:
            raise RuntimeError("Invalid model provider.")

    async def generate(
        self,
        messages: list[dict],
        max_tokens: int | None = None,
    ) -> str:
        parts = []

        async for text in self.stream(messages, max_tokens):
            parts.append(text)

        return "".join(parts)

    async def generate_structured(
        self,
        messages: list[dict],
        schema: dict[str, Any],
        name: str = "response",
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        """Generate and validate native JSON Schema output when supported."""
        self.require_capability("structured_output")
        if self.adapter != "openai_compatible":
            raise CapabilityError(
                "structured_output",
                self.adapter,
                self.model,
                "structured output is not implemented by this adapter",
            )
        if not isinstance(schema, dict):
            raise TypeError("Structured output schema must be a dictionary.")
        if schema.get("type") != "object":
            raise ValueError("Structured output schema root must be an object.")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Structured output name cannot be empty.")
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise ValueError(
                f"Invalid structured output JSON Schema: {exc.message}"
            ) from exc

        request = {
            "model": self.model,
            "messages": messages,
            "max_tokens": self._resolve_max_tokens(max_tokens),
            "temperature": self.temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": name,
                    "strict": True,
                    "schema": schema,
                },
            },
        }
        try:
            response = await self.client.chat.completions.create(**request)
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            if self._is_feature_rejection(exc, "structured_output"):
                raise CapabilityError(
                    "structured_output",
                    self.adapter,
                    self.model,
                    f"the endpoint rejected JSON Schema output (HTTP {status})",
                ) from exc
            raise

        if not response.choices:
            raise RuntimeError("Model returned no response choices.")
        content = response.choices[0].message.content
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Model returned an empty structured response.")
        try:
            value = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ValueError("Model returned invalid JSON structured output.") from exc
        errors = list(Draft202012Validator(schema).iter_errors(value))
        if errors:
            first = errors[0]
            location = ".".join(str(part) for part in first.absolute_path)
            suffix = f" at {location}" if location else ""
            raise ValueError(
                f"Model structured output failed schema validation{suffix}: "
                f"{first.message}"
            )
        if not isinstance(value, dict):
            raise ValueError("Structured output must be a JSON object.")
        self._mark_capability_verified("structured_output")
        return value

    async def generate_turn(
        self,
        messages: list[dict],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
    ) -> AssistantTurn:
        """请求模型并返回统一的 AssistantTurn。

        tools 使用 Aether 标准格式：
        [
            {
                "name": "calculator",
                "description": "执行数学计算",
                "parameters": {...JSON Schema...}
            }
        ]
        """

        max_tokens = self._resolve_max_tokens(max_tokens)

        normalized_tools = self._validate_tool_definitions(
            [] if tools is None else tools
        )
        if normalized_tools:
            self.require_capability("tool_calling")

        if self.adapter == "openai_compatible":
            turn = await self._generate_openai_turn(
                messages,
                normalized_tools,
                max_tokens,
            )
            if normalized_tools and turn.has_tool_calls:
                self._mark_capability_verified("tool_calling")
            return turn

        if self.adapter == "anthropic":
            turn = await self._generate_anthropic_turn(
                messages,
                normalized_tools,
                max_tokens,
            )
            if normalized_tools:
                self._mark_capability_verified("tool_calling")
            return turn

        raise RuntimeError("Invalid model provider.")

    async def _generate_openai_turn(
        self,
        messages: list[dict],
        tools: list[dict[str, Any]],
        max_tokens: int,
    ) -> AssistantTurn:

        request: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": self.temperature,
        }

        if tools:
            request["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool["name"],
                        "description": tool["description"],
                        "parameters": tool["parameters"],
                    },
                }
                for tool in tools
            ]
            request["tool_choice"] = "auto"

        try:
            response = await self.client.chat.completions.create(**request)
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            if tools and self._is_feature_rejection(exc, "tool_calling"):
                raise CapabilityError(
                    "tool_calling",
                    self.adapter,
                    self.model,
                    f"the endpoint rejected a tool-calling request (HTTP {status})",
                ) from exc
            raise

        if not response.choices:
            raise RuntimeError(
                "Model returned no response choices."
            )

        message = response.choices[0].message
        content = message.content
        tool_calls = []

        for item in message.tool_calls or []:
            function = item.function

            try:
                arguments = json.loads(function.arguments or "{}")
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"Model returned invalid JSON arguments "
                    f"for tool '{function.name}': {exc}"
                ) from exc

            if not isinstance(arguments, dict):
                raise ValueError(
                    f"Tool arguments must be a JSON object: "
                    f"{function.name}"
                )

            tool_calls.append(
                ToolCall(
                    call_id=item.id,
                    name=function.name,
                    arguments=arguments,
                )
            )

        finish_reason = (
            response.choices[0].finish_reason or "stop"
        )

        return AssistantTurn(
            content=content,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
        )

    async def _generate_anthropic_turn(
        self,
        messages: list[dict],
        tools: list[dict[str, Any]],
        max_tokens: int,
    ) -> AssistantTurn:

        system_messages = [
            item["content"]
            for item in messages
            if item["role"] == "system"
        ]

        conversation = [
            {
                "role": item["role"],
                "content": item["content"],
            }
            for item in messages
            if item["role"] in ("user", "assistant")
        ]

        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": "\n\n".join(system_messages),
            "messages": conversation,
            "temperature": self.temperature,
        }

        if tools:
            request["tools"] = [
                {
                    "name": tool["name"],
                    "description": tool["description"],
                    "input_schema": tool["parameters"],
                }
                for tool in tools
            ]

        try:
            response = await self.client.messages.create(**request)
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            if tools and self._is_feature_rejection(exc, "tool_calling"):
                raise CapabilityError(
                    "tool_calling",
                    self.adapter,
                    self.model,
                    f"the endpoint rejected a tool-use request (HTTP {status})",
                ) from exc
            raise

        text_parts = []
        tool_calls = []

        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)

            elif block.type == "tool_use":
                if not isinstance(block.input, dict):
                    raise ValueError(
                        f"Anthropic returned invalid tool input: "
                        f"{block.name}"
                    )

                tool_calls.append(
                    ToolCall(
                        call_id=block.id,
                        name=block.name,
                        arguments=block.input,
                    )
                )

        content = "".join(text_parts) or None

        finish_reason = (
            "tool_calls"
            if tool_calls
            else response.stop_reason or "stop"
        )

        return AssistantTurn(
            content=content,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
        )

    @staticmethod
    def _is_feature_rejection(exc: Exception, capability: str) -> bool:
        """Avoid classifying unrelated HTTP validation errors as capability failures."""
        if getattr(exc, "status_code", None) not in {400, 404, 422}:
            return False
        message = str(exc).lower()
        feature_terms = {
            "tool_calling": ("tool", "function calling", "tool_choice"),
            "streaming": ("stream", "streaming"),
            "structured_output": ("json_schema", "response_format", "structured output"),
        }
        rejection_terms = (
            "unsupported",
            "not supported",
            "does not support",
            "not support",
            "unknown parameter",
            "unrecognized parameter",
            "not implemented",
            "not available",
        )
        return (
            any(term in message for term in feature_terms[capability])
            and any(term in message for term in rejection_terms)
        )

    def _resolve_max_tokens(self, value: int | None) -> int:
        """解析并验证本次请求的输出 token 上限。"""
        resolved = self.max_tokens if value is None else value
        if (
            isinstance(resolved, bool)
            or not isinstance(resolved, int)
            or resolved <= 0
        ):
            raise ValueError("max_tokens must be a positive integer.")
        return resolved

    @staticmethod
    def _validate_tool_definitions(
        tools: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """验证 Aether 标准工具定义。"""

        if not isinstance(tools, list):
            raise TypeError("Tools must be a list.")

        normalized = []
        names = set()

        for tool in tools:
            if not isinstance(tool, dict):
                raise TypeError(
                    "Each tool definition must be a dictionary."
                )

            name = tool.get("name")
            description = tool.get("description")
            parameters = tool.get("parameters")

            if not isinstance(name, str) or not name.strip():
                raise ValueError("Tool name cannot be empty.")

            if name in names:
                raise ValueError(
                    f"Duplicate tool definition: {name}"
                )

            if (
                not isinstance(description, str)
                or not description.strip()
            ):
                raise ValueError(
                    f"Tool description cannot be empty: {name}"
                )

            if not isinstance(parameters, dict):
                raise TypeError(
                    f"Tool parameters must be a dictionary: {name}"
                )

            try:
                Draft202012Validator.check_schema(parameters)
            except SchemaError as exc:
                raise ValueError(
                    f"Invalid JSON Schema for tool '{name}': {exc.message}"
                ) from exc

            names.add(name)

            normalized.append({
                "name": name,
                "description": description,
                "parameters": parameters,
            })

        return normalized

    async def _stream_openai(
        self,
        messages: list[dict],
        max_tokens: int,
    ) -> AsyncIterator[str]:
        try:
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=self.temperature,
                stream=True,
            )
            async for chunk in response:
                if not chunk.choices:
                    continue
                content = chunk.choices[0].delta.content
                if isinstance(content, str) and content:
                    yield content
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            if self._is_feature_rejection(exc, "streaming"):
                raise CapabilityError(
                    "streaming",
                    self.adapter,
                    self.model,
                    f"the endpoint rejected a streaming request (HTTP {status})",
                ) from exc
            raise

    async def _stream_anthropic(
        self,
        messages: list[dict],
        max_tokens: int,
    ) -> AsyncIterator[str]:

        system_messages = [
            item["content"]
            for item in messages
            if item["role"] == "system"
        ]

        conversation = [
            {
                "role": item["role"],
                "content": item["content"],
            }
            for item in messages
            if item["role"] in ("user", "assistant")
        ]

        try:
            async with self.client.messages.stream(
                model=self.model,
                max_tokens=max_tokens,
                system="\n\n".join(system_messages),
                messages=conversation,
                temperature=self.temperature,
            ) as response:
                async for text in response.text_stream:
                    if text:
                        yield text
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            if self._is_feature_rejection(exc, "streaming"):
                raise CapabilityError(
                    "streaming",
                    self.adapter,
                    self.model,
                    f"the endpoint rejected a streaming request (HTTP {status})",
                ) from exc
            raise

    async def close(self):
        if self.client is not None:
            await self.client.close()
