
import json
from collections.abc import AsyncIterator
from typing import Any

from aether.core.task import AgentTask, TaskStatus
from aether.models.gateway import ModelGateway
from aether.tools.base import ToolResult
from aether.tools.builtin import register_builtin_tools
from aether.tools.executor import ToolExecutor
from aether.tools.protocol import (
    AssistantTurn,
    ToolCallResult,
)
from aether.tools.registry import ToolRegistry
from aether.tools.tool_controller import ToolController


class AgentRuntime:
    """Aether Agent 核心运行时，负责模型推理和工具调用闭环。"""

    SYSTEM_PROMPT = (
        "You are Aether, a capable general-purpose AI agent. "
        "Understand the user's goal, plan your work, and use available "
        "tools when they are useful. Always inspect tool results before "
        "continuing. Never claim that an operation succeeded unless the "
        "tool result confirms it. If a tool fails, explain the problem "
        "or try a reasonable alternative. Provide a clear final answer."
    )

    def __init__(
        self,
        model_gateway: Any | None = None,
        tool_registry: ToolRegistry | None = None,
        tool_executor: ToolExecutor | None = None,
        tool_controller: ToolController | None = None,
        max_tool_rounds: int = 8,
        approval_required_tools: set[str] | None = None,
        approval_handler: Any | None = None,
    ):
        if (
            isinstance(max_tool_rounds, bool)
            or not isinstance(max_tool_rounds, int)
            or max_tool_rounds < 1
        ):
            raise ValueError("max_tool_rounds must be a positive integer.")

        self.tasks: dict[str, AgentTask] = {}

        self.model = (
            model_gateway
            if model_gateway is not None
            else ModelGateway()
        )

        self.tool_registry = (
            tool_registry
            if tool_registry is not None
            else ToolRegistry()
        )

        if self.tool_registry.count() == 0:
            register_builtin_tools(self.tool_registry)

        self.tool_executor = (
            tool_executor
            if tool_executor is not None
            else ToolExecutor(self.tool_registry)
        )

        if self.tool_executor.registry is not self.tool_registry:
            raise ValueError(
                "ToolExecutor must use the same ToolRegistry."
            )

        self.tool_controller = (
            tool_controller
            if tool_controller is not None
            else ToolController(
                registry=self.tool_registry,
                executor=self.tool_executor,
                approval_required_tools=approval_required_tools,
                approval_handler=approval_handler,
            )
        )

        if self.tool_controller.registry is not self.tool_registry:
            raise ValueError(
                "ToolController must use the same ToolRegistry."
            )

        if self.tool_controller.executor is not self.tool_executor:
            raise ValueError(
                "ToolController must use the same ToolExecutor."
            )

        self.max_tool_rounds = max_tool_rounds

    async def create_task(self, goal: str) -> AgentTask:
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("Task goal cannot be empty")

        task = AgentTask(goal=goal)
        self.tasks[task.task_id] = task
        return task

    async def run_task_stream(
        self,
        task_id: str,
    ) -> AsyncIterator[str]:

        task = self.tasks.get(task_id)

        if task is None:
            raise ValueError(f"Task not found: {task_id}")

        if task.status != TaskStatus.CREATED:
            raise RuntimeError(
                f"Task cannot run from status: {task.status.value}"
            )

        task.set_status(TaskStatus.RUNNING)
        result_parts: list[str] = []

        try:
            async for text in self.execute_stream(task):
                result_parts.append(text)
                yield text

            task.result = "".join(result_parts)
            task.set_status(TaskStatus.COMPLETED)

        except Exception as exc:
            task.error = str(exc)
            task.set_status(TaskStatus.FAILED)
            raise

    async def run_task(self, task_id: str) -> AgentTask:
        async for _ in self.run_task_stream(task_id):
            pass

        return self.tasks[task_id]

    async def execute_stream(
        self,
        task: AgentTask,
    ) -> AsyncIterator[str]:
        """执行完整的模型推理与工具调用循环。"""

        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": self.SYSTEM_PROMPT,
            },
            {
                "role": "user",
                "content": task.goal,
            },
        ]

        tools = self._build_model_tools()
        tool_rounds = 0

        while True:
            turn = await self.model.generate_turn(
                messages=messages,
                tools=tools,
            )

            if not isinstance(turn, AssistantTurn):
                raise TypeError(
                    "Model generate_turn must return AssistantTurn."
                )

            if turn.content:
                yield turn.content

            if not turn.has_tool_calls:
                break

            if tool_rounds >= self.max_tool_rounds:
                raise RuntimeError(
                    "Maximum tool calling rounds exceeded: "
                    f"{self.max_tool_rounds}"
                )

            tool_rounds += 1

            provider = self._get_provider()

            if provider == "anthropic":
                self._append_anthropic_assistant_message(
                    messages,
                    turn,
                )
            else:
                self._append_openai_assistant_message(
                    messages,
                    turn,
                )

            results = await self.tool_controller.handle_turn(turn)

            if provider == "anthropic":
                self._append_anthropic_tool_results(
                    messages,
                    results,
                )
            else:
                self._append_openai_tool_results(
                    messages,
                    results,
                )

    async def execute(self, task: AgentTask) -> str:
        """非流式执行接口。"""

        result_parts = []

        async for text in self.execute_stream(task):
            result_parts.append(text)

        return "".join(result_parts)

    def _build_model_tools(self) -> list[dict[str, Any]]:
        """将内部工具定义转换为模型统一工具描述。"""

        return [
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            }
            for tool in self.tool_registry.list_tools()
        ]

    def _get_provider(self) -> str:
        """识别当前模型提供商。"""

        provider = getattr(self.model, "provider", None)

        if not provider:
            model_info = self.model.get_model_info()

            if isinstance(model_info, dict):
                provider = model_info.get("provider")

        if not isinstance(provider, str) or not provider.strip():
            raise RuntimeError(
                "Cannot determine model provider. "
                "ModelGateway must expose its provider."
            )

        provider = provider.lower().strip()

        if provider not in {"openai", "deepseek", "anthropic"}:
            raise ValueError(
                f"Unsupported model provider: {provider}"
            )

        return provider

    @staticmethod
    def _append_openai_assistant_message(
        messages: list[dict[str, Any]],
        turn: AssistantTurn,
    ) -> None:
        """追加 OpenAI / DeepSeek 格式的 assistant 工具调用消息。"""

        messages.append(
            {
                "role": "assistant",
                "content": turn.content,
                "tool_calls": [
                    {
                        "id": call.call_id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(
                                call.arguments,
                                ensure_ascii=False,
                            ),
                        },
                    }
                    for call in turn.tool_calls
                ],
            }
        )

    @staticmethod
    def _append_openai_tool_results(
        messages: list[dict[str, Any]],
        results: list[ToolCallResult],
    ) -> None:
        """追加 OpenAI / DeepSeek 格式的工具执行结果。"""

        for result in results:
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": result.call_id,
                    "content": json.dumps(
                        result.to_dict(),
                        ensure_ascii=False,
                        default=str,
                    ),
                }
            )

    @staticmethod
    def _append_anthropic_assistant_message(
        messages: list[dict[str, Any]],
        turn: AssistantTurn,
    ) -> None:
        """追加 Anthropic 格式的 assistant 消息。"""

        content_blocks = []

        if turn.content:
            content_blocks.append(
                {
                    "type": "text",
                    "text": turn.content,
                }
            )

        for call in turn.tool_calls:
            content_blocks.append(
                {
                    "type": "tool_use",
                    "id": call.call_id,
                    "name": call.name,
                    "input": call.arguments,
                }
            )

        messages.append(
            {
                "role": "assistant",
                "content": content_blocks,
            }
        )

    @staticmethod
    def _append_anthropic_tool_results(
        messages: list[dict[str, Any]],
        results: list[ToolCallResult],
    ) -> None:
        """追加 Anthropic 格式的工具执行结果。"""

        content_blocks = []

        for result in results:
            content_blocks.append(
                {
                    "type": "tool_result",
                    "tool_use_id": result.call_id,
                    "content": json.dumps(
                        result.to_dict(),
                        ensure_ascii=False,
                        default=str,
                    ),
                    "is_error": not result.success,
                }
            )

        messages.append(
            {
                "role": "user",
                "content": content_blocks,
            }
        )

    def get_model_info(self) -> dict:
        return self.model.get_model_info()

    def get_task(self, task_id: str) -> AgentTask | None:
        return self.tasks.get(task_id)

    def list_tasks(self) -> list[AgentTask]:
        return list(self.tasks.values())

    async def close(self):
        await self.model.close()
