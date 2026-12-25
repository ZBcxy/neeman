
import json
import os
from collections.abc import AsyncIterator
from typing import Any

from dotenv import load_dotenv
from openai import AsyncOpenAI
from anthropic import AsyncAnthropic

from aether.tools.protocol import AssistantTurn, ToolCall

load_dotenv()


class ModelGateway:
    """Aether 统一模型网关。

    支持 OpenAI、DeepSeek 和 Anthropic。
    将不同提供商的工具调用响应转换为 AssistantTurn。
    """

    def __init__(self):
        self.provider = os.getenv(
            "AETHER_PROVIDER", "openai"
        ).strip().lower()

        self.client = None
        self.model = None

        if self.provider == "openai":
            api_key = os.getenv("OPENAI_API_KEY")
            if not api_key:
                raise RuntimeError("OPENAI_API_KEY is missing.")

            self.model = os.getenv("OPENAI_MODEL", "gpt-4.1")
            base_url = os.getenv("OPENAI_BASE_URL") or None

            self.client = AsyncOpenAI(
                api_key=api_key,
                base_url=base_url,
                timeout=60.0,
                max_retries=2,
            )

        elif self.provider == "anthropic":
            api_key = os.getenv("ANTHROPIC_API_KEY")
            if not api_key:
                raise RuntimeError("ANTHROPIC_API_KEY is missing.")

            self.model = os.getenv(
                "ANTHROPIC_MODEL", "claude-sonnet-4-5"
            )
            base_url = os.getenv("ANTHROPIC_BASE_URL") or None

            self.client = AsyncAnthropic(
                api_key=api_key,
                base_url=base_url,
                timeout=60.0,
                max_retries=2,
            )

        elif self.provider == "deepseek":
            api_key = os.getenv("DEEPSEEK_API_KEY")
            if not api_key:
                raise RuntimeError("DEEPSEEK_API_KEY is missing.")

            self.model = os.getenv(
                "DEEPSEEK_MODEL", "deepseek-chat"
            )
            base_url = os.getenv(
                "DEEPSEEK_BASE_URL",
                "https://api.deepseek.com",
            )

            self.client = AsyncOpenAI(
                api_key=api_key,
                base_url=base_url,
                timeout=60.0,
                max_retries=2,
            )

        else:
            raise ValueError(
                f"Unsupported model provider: {self.provider}"
            )

    def get_model_info(self) -> dict:
        return {
            "provider": self.provider,
            "model": self.model,
        }

    async def stream(
        self,
        messages: list[dict],
        max_tokens: int = 4096,
    ) -> AsyncIterator[str]:

        if self.provider in ("openai", "deepseek"):
            async for text in self._stream_openai(
                messages, max_tokens
            ):
                yield text

        elif self.provider == "anthropic":
            async for text in self._stream_anthropic(
                messages, max_tokens
            ):
                yield text

        else:
            raise RuntimeError("Invalid model provider.")

    async def generate(
        self,
        messages: list[dict],
        max_tokens: int = 4096,
    ) -> str:
        parts = []

        async for text in self.stream(messages, max_tokens):
            parts.append(text)

        return "".join(parts)

    async def generate_turn(
        self,
        messages: list[dict],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 4096,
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

        normalized_tools = self._validate_tool_definitions(
            tools or []
        )

        if self.provider in ("openai", "deepseek"):
            return await self._generate_openai_turn(
                messages,
                normalized_tools,
                max_tokens,
            )

        if self.provider == "anthropic":
            return await self._generate_anthropic_turn(
                messages,
                normalized_tools,
                max_tokens,
            )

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
            "temperature": 0.7,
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

        response = await self.client.chat.completions.create(
            **request
        )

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
            "temperature": 0.7,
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

        response = await self.client.messages.create(
            **request
        )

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

        response = await self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            max_tokens=max_tokens,
            temperature=0.7,
            stream=True,
        )

        async for chunk in response:
            if not chunk.choices:
                continue

            content = chunk.choices[0].delta.content

            if isinstance(content, str) and content:
                yield content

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

        async with self.client.messages.stream(
            model=self.model,
            max_tokens=max_tokens,
            system="\n\n".join(system_messages),
            messages=conversation,
            temperature=0.7,
        ) as response:

            async for text in response.text_stream:
                if text:
                    yield text

    async def close(self):
        if self.client is not None:
            await self.client.close()
