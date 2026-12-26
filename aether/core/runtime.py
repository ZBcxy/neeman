import asyncio
import json
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timezone
from typing import Any

from aether.config.settings import Settings
from aether.config.paths import PathManager
from aether.config.secrets import SecretManager
from aether.core.task import AgentTask, TaskStatus
from aether.core.task_storage import TaskStorage
from aether.models.gateway import ModelGateway
from aether.logging.redactor import SecretRedactor
from aether.planning.engine import PlanningEngine
from aether.planning.models import (
    PlanStatus,
    PlanStepStatus,
)
from aether.security import ToolPermission, ToolPermissionPolicy
from aether.tools.audit import AuditStorage
from aether.tools.builtin import register_builtin_tools
from aether.tools.executor import ToolExecutor
from aether.tools.protocol import AssistantTurn, ToolCallResult
from aether.tools.registry import ToolRegistry
from aether.tools.tool_controller import ToolController


class TaskInterruptionError(RuntimeError):
    """A task step may have performed side effects and needs reconciliation."""


class AgentRuntime:
    """Aether Agent 核心运行时，负责规划、执行和恢复任务。"""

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
        task_storage: TaskStorage | None = None,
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
            raise ValueError("Approval-required tool names must be non-empty strings.")

        self.settings = settings
        self.task_storage = task_storage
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
                raise TypeError("Injected ToolExecutor must use a SecretRedactor.")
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
        self.planning_engine = None
        if (
            settings.runtime.planning_enabled
            and callable(getattr(self.model, "generate", None))
        ):
            self.planning_engine = PlanningEngine(
                self.model,
                max_steps=settings.runtime.max_plan_steps,
                max_replans=settings.runtime.max_replans,
                max_step_attempts=settings.runtime.max_step_attempts,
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
            raise ValueError("ToolExecutor must use the same ToolRegistry.")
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
            raise ValueError("ToolController must use the same ToolRegistry.")
        if self.tool_controller.executor is not self.tool_executor:
            raise ValueError("ToolController must use the same ToolExecutor.")
        self.max_tool_rounds = effective_max_tool_rounds

    def _persist_task(self, task: AgentTask) -> None:
        task.updated_at = datetime.now(timezone.utc)
        if self.task_storage is not None:
            self.task_storage.save(task)

    async def create_task(self, goal: str) -> AgentTask:
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("Task goal cannot be empty")
        task = AgentTask(goal=goal)
        self.tasks[task.task_id] = task
        self._persist_task(task)
        return task

    def load_task(self, task_id: str) -> AgentTask:
        if self.task_storage is None:
            raise RuntimeError("Task recovery requires configured TaskStorage.")
        task = self.task_storage.get(task_id)
        if task is None:
            raise ValueError(f"Task not found: {task_id}")
        if task.status == TaskStatus.RUNNING:
            task.set_status(TaskStatus.PAUSED)
            if task.plan is not None:
                for step in task.plan.steps:
                    if step.status == PlanStepStatus.RUNNING:
                        step.set_status(PlanStepStatus.INTERRUPTED)
                        step.error = (
                            "Execution was interrupted by process shutdown. "
                            "External side effects may have occurred; reconcile "
                            "this step before resuming."
                        )
                task.plan.set_status(PlanStatus.PAUSED)
            self.task_storage.save(task)
        self.tasks[task.task_id] = task
        return task

    def resolve_interrupted_step(
        self,
        task_id: str,
        step_id: str,
        completed: bool,
        result: str | None = None,
    ) -> AgentTask:
        task = self.tasks.get(task_id) or self.load_task(task_id)
        if task.plan is None:
            raise ValueError("Task has no execution plan.")
        if not isinstance(completed, bool):
            raise TypeError("completed must be a boolean.")
        step = next(
            (item for item in task.plan.steps if item.step_id == step_id),
            None,
        )
        if step is None or step.status != PlanStepStatus.INTERRUPTED:
            raise ValueError("The requested step is not interrupted.")
        if completed:
            if not isinstance(result, str) or not result.strip():
                raise ValueError(
                    "A non-empty result is required to confirm completion."
                )
            step.result = result
            step.error = None
            step.set_status(PlanStepStatus.COMPLETED)
        else:
            step.result = None
            step.error = "Operator confirmed the step did not complete."
            step.attempts = max(0, step.attempts - 1)
            step.set_status(PlanStepStatus.PENDING)
        task.updated_at = datetime.now(timezone.utc)
        task.plan.set_status(PlanStatus.PAUSED)
        self._persist_task(task)
        return task

    async def run_task_stream(
        self,
        task_id: str,
    ) -> AsyncIterator[str]:
        task = self.tasks.get(task_id)
        if task is None:
            raise ValueError(f"Task not found: {task_id}")
        if task.status not in {TaskStatus.CREATED, TaskStatus.PAUSED}:
            raise RuntimeError(
                f"Task cannot run from status: {task.status.value}"
            )
        if (
            task.status == TaskStatus.PAUSED
            and task.plan is None
            and self.planning_engine is None
            and self.task_storage is not None
        ):
            raise RuntimeError(
                "This paused task has no plan checkpoint. Automatic replay "
                "is disabled because prior side effects cannot be determined."
            )
        if task.plan is not None and any(
            step.status == PlanStepStatus.INTERRUPTED
            for step in task.plan.steps
        ):
            raise RuntimeError(
                "Task contains interrupted steps. Reconcile them with "
                "resolve_interrupted_step() before resuming."
            )

        task.set_status(TaskStatus.RUNNING)
        self._persist_task(task)
        result_parts: list[str] = []
        try:
            if self.planning_engine is not None:
                stream = self._execute_planned_task_stream(task)
            else:
                stream = self.execute_stream(task)
            async for text in stream:
                result_parts.append(text)
                yield text
            if task.plan is not None:
                task.result = "\n".join(
                    step.result
                    for step in task.plan.steps
                    if step.status == PlanStepStatus.COMPLETED
                    and step.result
                )
            else:
                task.result = "".join(result_parts)
            task.error = None
            task.set_status(TaskStatus.COMPLETED)
            if task.plan is not None:
                task.plan.set_status(PlanStatus.COMPLETED)
            self._persist_task(task)
        except TaskInterruptionError as exc:
            task.error = self.redactor.redact_text(str(exc))
            task.set_status(TaskStatus.PAUSED)
            if task.plan is not None:
                task.plan.set_status(PlanStatus.PAUSED)
            self._persist_task(task)
            raise
        except asyncio.CancelledError:
            task.set_status(TaskStatus.PAUSED)
            if task.plan is not None:
                for step in task.plan.steps:
                    if step.status == PlanStepStatus.RUNNING:
                        step.set_status(PlanStepStatus.INTERRUPTED)
                        step.error = (
                            "Execution was cancelled. External side effects "
                            "may have occurred; reconcile before resuming."
                        )
                task.plan.set_status(PlanStatus.PAUSED)
            self._persist_task(task)
            raise
        except Exception as exc:
            task.error = self.redactor.redact_text(str(exc))
            task.set_status(TaskStatus.FAILED)
            if task.plan is not None:
                task.plan.set_status(PlanStatus.FAILED)
            self._persist_task(task)
            raise

    async def run_task(self, task_id: str) -> AgentTask:
        async for _ in self.run_task_stream(task_id):
            pass
        return self.tasks[task_id]

    async def _execute_planned_task_stream(
        self,
        task: AgentTask,
    ) -> AsyncIterator[str]:
        if self.planning_engine is None:
            raise RuntimeError("Planning engine is not configured.")
        if task.plan is None:
            task.plan = await self.planning_engine.create_plan(task.goal)
            task.plan.set_status(PlanStatus.READY)
            self._persist_task(task)

        task.plan.set_status(PlanStatus.RUNNING)
        self._persist_task(task)

        while not task.plan.is_complete:
            plan = task.plan
            ready_steps = plan.ready_steps()
            if not ready_steps:
                if task.replan_count >= self.settings.runtime.max_replans:
                    raise RuntimeError(
                        "Planning recovery limit exceeded; unresolved steps remain."
                    )
                feedback = "; ".join(
                    f"{step.step_id}: {step.error or step.status.value}"
                    for step in plan.steps
                    if step.status not in {
                        PlanStepStatus.COMPLETED,
                        PlanStepStatus.SKIPPED,
                    }
                )
                plan = await self.planning_engine.replan(
                    task.goal,
                    plan,
                    feedback or "The remaining plan cannot make progress.",
                )
                task.plan = plan
                task.plan.set_status(PlanStatus.RUNNING)
                task.replan_count += 1
                self._persist_task(task)
                continue

            for step in ready_steps:
                step.attempts += 1
                step.set_status(PlanStepStatus.RUNNING)
                self._persist_task(task)
                completed_context = [
                    {
                        "step_id": completed_step.step_id,
                        "description": completed_step.description,
                        "result": completed_step.result,
                        "evidence": completed_step.evidence,
                    }
                    for completed_step in task.plan.steps
                    if completed_step.status == PlanStepStatus.COMPLETED
                ]
                attempt_goal = (
                    f"Overall task goal: {task.goal}\n\n"
                    f"Current plan step: {step.description}\n\n"
                    "Verified completed steps and their results:\n"
                    f"{json.dumps(completed_context, ensure_ascii=False, default=str)}"
                )
                if step.attempts > 1 and step.error:
                    attempt_goal += (
                        "\n\nThe previous attempt did not satisfy verification. "
                        f"Address this feedback: {step.error}\n"
                        f"Previous observed result: {step.result or '(empty)'}\n"
                        f"Previous tool evidence: "
                        f"{json.dumps(step.evidence, ensure_ascii=False, default=str)}"
                    )
                # Reuse the parent task ID so tool audit records remain
                # correlated to the user-visible task across plan steps.
                step_task = AgentTask(
                    goal=attempt_goal,
                    task_id=task.task_id,
                )
                step_output: list[str] = []
                try:
                    def persist_observation(record: dict[str, Any]) -> None:
                        step.evidence.append(record)
                        step.updated_at = datetime.now(timezone.utc)
                        task.plan.updated_at = datetime.now(timezone.utc)
                        self._persist_task(task)

                    async for text in self.execute_stream(
                        step_task,
                        observation_handler=persist_observation,
                    ):
                        step_output.append(text)
                        yield text
                    observed_result = "".join(step_output)
                    step.evidence = list(step_task.observations)
                    complete, reason = (
                        await self.planning_engine.validate_step_result(
                            task.goal,
                            step,
                            observed_result,
                            evidence=step.evidence,
                        )
                    )
                    if complete:
                        step.result = observed_result
                        step.error = None
                        step.set_status(PlanStepStatus.COMPLETED)
                    else:
                        step.result = observed_result
                        step.error = reason or "Step result was not verified."
                        if step.attempts >= step.max_attempts:
                            step.set_status(PlanStepStatus.FAILED)
                        else:
                            step.set_status(PlanStepStatus.PENDING)
                except asyncio.CancelledError:
                    step.result = "".join(step_output)
                    step.evidence = list(step_task.observations)
                    step.set_status(PlanStepStatus.INTERRUPTED)
                    step.error = (
                        "Execution was cancelled. External side effects may "
                        "have occurred; reconcile before resuming."
                    )
                    self._persist_task(task)
                    raise
                except Exception as exc:
                    step.result = "".join(step_output)
                    step.evidence = list(step_task.observations)
                    step.error = self.redactor.redact_text(str(exc))
                    if step_task.observations:
                        step.set_status(PlanStepStatus.INTERRUPTED)
                        self._persist_task(task)
                        raise TaskInterruptionError(
                            "A plan step failed after tool execution evidence "
                            "was recorded. Reconcile the step before resuming."
                        ) from exc
                    step.set_status(PlanStepStatus.FAILED)
                task.updated_at = datetime.now(timezone.utc)
                self._persist_task(task)

        goal_complete, goal_reason = (
            await self.planning_engine.validate_task_result(
                task.goal,
                task.plan,
            )
        )
        if not goal_complete:
            if task.replan_count >= self.settings.runtime.max_replans:
                raise RuntimeError(
                    "Overall task result could not be verified within the "
                    "configured replanning limit: "
                    f"{goal_reason}"
                )
            task.plan = await self.planning_engine.replan(
                task.goal,
                task.plan,
                f"Overall goal verification failed: {goal_reason}",
            )
            task.replan_count += 1
            self._persist_task(task)
            async for text in self._execute_planned_task_stream(task):
                yield text
            return

        task.plan.set_status(PlanStatus.COMPLETED)
        self._persist_task(task)

    async def execute_stream(
        self,
        task: AgentTask,
        observation_handler: Callable[[dict[str, Any]], None] | None = None,
    ) -> AsyncIterator[str]:
        """执行完整的模型推理与工具调用循环。"""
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
                raise TypeError("Model generate_turn must return AssistantTurn.")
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
            provider = self._get_provider()
            if provider == "anthropic":
                self._append_anthropic_assistant_message(messages, turn)
            else:
                self._append_openai_assistant_message(messages, turn)
            results = await self.tool_controller.handle_turn(
                turn,
                task_id=task.task_id,
            )
            for result in results:
                observation = result.to_dict()
                task.observations.append(observation)
                if observation_handler is not None:
                    observation_handler(observation)
            if provider == "anthropic":
                self._append_anthropic_tool_results(messages, results)
            else:
                self._append_openai_tool_results(messages, results)

    async def execute(self, task: AgentTask) -> str:
        """非流式执行接口。"""
        result_parts = []
        async for text in self.execute_stream(task):
            result_parts.append(text)
        return "".join(result_parts)

    def _build_model_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            }
            for tool in self.tool_registry.list_tools()
        ]

    def _get_provider(self) -> str:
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
            raise ValueError(f"Unsupported model provider: {provider}")
        return provider

    @staticmethod
    def _append_openai_assistant_message(
        messages: list[dict[str, Any]],
        turn: AssistantTurn,
    ) -> None:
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
        messages.append({"role": "assistant", "content": content_blocks})

    @staticmethod
    def _append_anthropic_tool_results(
        messages: list[dict[str, Any]],
        results: list[ToolCallResult],
    ) -> None:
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
        if self.task_storage is not None:
            stored = self.task_storage.list_tasks()
            result: list[AgentTask] = []
            for persisted in stored:
                active = self.tasks.get(persisted.task_id)
                if active is not None:
                    result.append(active)
                    continue
                if persisted.status == TaskStatus.RUNNING:
                    persisted = self.load_task(persisted.task_id)
                else:
                    self.tasks[persisted.task_id] = persisted
                result.append(persisted)
            return result
        return list(self.tasks.values())

    async def close(self):
        await self.model.close()
