import json
from collections.abc import AsyncIterator
from typing import Any

from aether.config.settings import Settings
from aether.config.paths import PathManager
from aether.config.secrets import SecretManager
from aether.core.task import AgentTask, TaskStatus
from aether.models.gateway import ModelGateway
from aether.logging.redactor import SecretRedactor
from aether.security import ToolPermission, ToolPermissionPolicy
from aether.tools.audit import AuditStorage
from aether.tools.builtin import register_builtin_tools
from aether.tools.executor import ToolExecutor
from aether.tools.protocol import AssistantTurn, ToolCallResult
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
        max_tool_rounds: int | None = None,
        approval_required_tools: set[str] | None = None,
        approval_handler: Any | None = None,
        settings: Settings | None = None,
        permission_policy: ToolPermissionPolicy | None = None,
        register_builtins: bool = True,
        audit_storage: AuditStorage | None = None,
        secret_manager: SecretManager | None = None,
        redactor: SecretRedactor | None = None,
    ):
        if settings is None:
            settings = Settings()
        elif not isinstance(settings, Settings):
            raise TypeError("settings must be a Settings instance.")

        effective_max_tool_rounds = (
            settings.runtime.max_tool_rounds
            if max_tool_rounds is None
            else max_tool_rounds
        )

        if (
            isinstance(effective_max_tool_rounds, bool)
            or not isinstance(effective_max_tool_rounds, int)
            or effective_max_tool_rounds < 1
        ):
            raise ValueError("max_tool_rounds must be a positive integer.")

        if approval_required_tools is None:
            approval_required_tools = set()
        elif not isinstance(approval_required_tools, set):
            raise TypeError("approval_required_tools must be a set.")

        if any(
            not isinstance(name, str) or not name.strip()
            for name in approval_required_tools
        ):
            raise ValueError(
                "Approval-required tool names must be non-empty strings."
            )

        self.settings = settings
        self.secret_manager = secret_manager or SecretManager(
            env_file=PathManager().env_file
        )
        if redactor is not None and not isinstance(redactor, SecretRedactor):
            raise TypeError("redactor must be a SecretRedactor instance.")
        self.redactor = redactor or SecretRedactor(
            secrets=self.secret_manager.get_secrets()
        )
        if tool_executor is not None and redactor is None:
            if not isinstance(tool_executor.redactor, SecretRedactor):
                raise TypeError(
                    "Injected ToolExecutor must use a SecretRedactor."
                )
            # Preserve an injected executor's redaction policy while adding
            # secrets known to the runtime's shared SecretManager.
            self.redactor = tool_executor.redactor
            for secret in self.secret_manager.get_secrets():
                self.redactor.add_secret(secret)
        self.tasks: dict[str, AgentTask] = {}
        self.model = (
            model_gateway
            if model_gateway is not None
            else ModelGateway(
                settings=settings.model,
                secret_manager=self.secret_manager,
            )
        )
        self.tool_registry = (
            tool_registry if tool_registry is not None else ToolRegistry()
        )

        if not isinstance(register_builtins, bool):
            raise TypeError("register_builtins must be a boolean.")

        if self.tool_registry.count() == 0 and register_builtins:
            register_builtin_tools(self.tool_registry)

        self.tool_executor = (
            tool_executor
            if tool_executor is not None
            else ToolExecutor(
                self.tool_registry,
                audit_storage=audit_storage,
                redactor=self.redactor,
            )
        )

        if self.tool_executor.registry is not self.tool_registry:
            raise ValueError(
                "ToolExecutor must use the same ToolRegistry."
            )
        if self.tool_executor.redactor is not self.redactor:
            self.tool_executor.redactor = self.redactor

        configured_permissions = {
            name: ToolPermission.REQUIRE_APPROVAL
            for name in settings.security.approval_required_tools
        }
        configured_permissions.update({
            name: ToolPermission.REQUIRE_APPROVAL
            for name in approval_required_tools
        })
        if tool_controller is not None:
            configured_permissions.update({
                name: ToolPermission.REQUIRE_APPROVAL
                for name in tool_controller.get_approval_required_tools()
            })

        effective_policy = permission_policy or ToolPermissionPolicy(
            default_permission=ToolPermission(
                settings.security.default_tool_permission
            ),
            tool_permissions=configured_permissions,
        )

        if tool_controller is not None:
            if (
                permission_policy is not None
                and tool_controller._permission_policy_explicit
            ):
                raise ValueError(
                    "ToolController already has an explicit permission "
                    "policy; do not also pass permission_policy."
                )
            if not tool_controller._permission_policy_explicit:
                # Replace the controller's safe standalone default with
                # the policy composed from this Runtime's Settings.
                tool_controller.permission_policy = effective_policy

        self.tool_controller = (
            tool_controller
            if tool_controller is not None
            else ToolController(
                registry=self.tool_registry,
                executor=self.tool_executor,
                approval_required_tools=approval_required_tools,
                approval_handler=approval_handler,
                permission_policy=effective_policy,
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

        self.max_tool_rounds = effective_max_tool_rounds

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
            task.error = self.redactor.redact_text(str(exc))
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
        """执行完整的模型推理与工具调用循环."""
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.SYSTEM_PROMPT},
            {"role": "user", "content": task.goal},
        ]
        tools = self._build_model_tools()
        tool_rounds = 0
        buffered_content: list[str] = []
        stream_output = self.settings.runtime.stream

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
                if stream_output:
                    yield turn.content
                else:
                    buffered_content.append(turn.content)
            if not turn.has_tool_calls:
                if buffered_content:
                    yield "".join(buffered_content)
                break
            if tool_rounds >= self.max_tool_rounds:
                raise RuntimeError(
                    "Maximum tool calling rounds exceeded: "
                    f"{self.max_tool_rounds}"
                )
            tool_rounds += 1
            adapter = self._get_adapter()

            if adapter == "anthropic":
                self._append_anthropic_assistant_message(messages, turn)
            else:
                self._append_openai_assistant_message(messages, turn)

            results = await self.tool_controller.handle_turn(
                turn,
                task_id=task.task_id,
            )
            if adapter == "anthropic":
                self._append_anthropic_tool_results(messages, results)
            else:
                self._append_openai_tool_results(messages, results)

    async def execute(self, task: AgentTask) -> str:
        """非流式执行接口."""
        result_parts = []
        async for text in self.execute_stream(task):
            result_parts.append(text)
        return "".join(result_parts)

    def _build_model_tools(self) -> list[dict[str, Any]]:
        """将内部工具定义转换为模型统一工具描述."""
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            }
            for tool in self.tool_registry.list_tools()
        ]

    def _get_adapter(self) -> str:
        """识别模型 API 协议适配器，不依赖模型厂商名称."""
        adapter = getattr(self.model, "adapter", None)
        get_model_info = getattr(self.model, "get_model_info", None)
        model_info = get_model_info() if callable(get_model_info) else {}
        if not adapter and isinstance(model_info, dict):
            adapter = model_info.get("adapter")
        if not adapter:
            # Backward compatibility for injected gateways exposing only
            # the historical provider field.
            adapter = getattr(self.model, "provider", None)
        if not adapter and isinstance(model_info, dict):
            adapter = model_info.get("provider")
        if not isinstance(adapter, str) or not adapter.strip():
            raise RuntimeError(
                "Cannot determine model adapter. "
                "ModelGateway must expose its adapter."
            )
        adapter = adapter.lower().strip()
        adapter_aliases = {
            "openai": "openai_compatible",
            "deepseek": "openai_compatible",
        }
        adapter = adapter_aliases.get(adapter, adapter)
        if adapter not in {"openai_compatible", "anthropic"}:
            raise ValueError(f"Unsupported model adapter: {adapter}")
        return adapter

    def _get_provider(self) -> str:
        """Deprecated compatibility alias; returns the protocol adapter."""
        return self._get_adapter()

    @staticmethod
    def _append_openai_assistant_message(
        messages: list[dict[str, Any]],
        turn: AssistantTurn,
    ) -> None:
        """追加 OpenAI / DeepSeek 格式的 assistant 工具调用消息."""
        messages.append({
            "role": "assistant",
            "content": turn.content,
            "tool_calls": [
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
                for call in turn.tool_calls
            ],
        })

    @staticmethod
    def _append_openai_tool_results(
        messages: list[dict[str, Any]],
        results: list[ToolCallResult],
    ) -> None:
        """追加 OpenAI / DeepSeek 格式的工具执行结果."""
        for result in results:
            messages.append({
                "role": "tool",
                "tool_call_id": result.call_id,
                "content": json.dumps(
                    result.to_dict(),
                    ensure_ascii=False,
                    default=str,
                ),
            })

    @staticmethod
    def _append_anthropic_assistant_message(
        messages: list[dict[str, Any]],
        turn: AssistantTurn,
    ) -> None:
        """追加 Anthropic 格式的 assistant 消息."""
        content_blocks = []
        if turn.content:
            content_blocks.append({"type": "text", "text": turn.content})
        for call in turn.tool_calls:
            content_blocks.append({
                "type": "tool_use",
                "id": call.call_id,
                "name": call.name,
                "input": call.arguments,
            })
        messages.append({
            "role": "assistant",
            "content": content_blocks,
        })

    @staticmethod
    def _append_anthropic_tool_results(
        messages: list[dict[str, Any]],
        results: list[ToolCallResult],
    ) -> None:
        """追加 Anthropic 格式的工具执行结果."""
        content_blocks = [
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
            for result in results
        ]
        messages.append({"role": "user", "content": content_blocks})

    def get_model_info(self) -> dict:
        return self.model.get_model_info()

    def get_task(self, task_id: str) -> AgentTask | None:
        return self.tasks.get(task_id)

    def list_tasks(self) -> list[AgentTask]:
        return list(self.tasks.values())

    async def close(self):
        await self.model.close()
