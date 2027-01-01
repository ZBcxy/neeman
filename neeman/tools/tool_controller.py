
import inspect
import shutil
import sys
import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from neeman.security import (
    ToolPermission,
    ToolPermissionPolicy,
)
from neeman.tools.executor import ToolExecutor
from neeman.tools.protocol import (
    AssistantTurn,
    ToolCall,
    ToolApprovalContext,
    ToolCallResult,
    ToolCallStatus,
)
from neeman.tools.registry import ToolRegistry
from neeman.tools.sandbox import SandboxManager


ApprovalHandler = Callable[
    [ToolCall],
    bool | Awaitable[bool],
]
ApprovalContextHandler = Callable[
    [ToolApprovalContext],
    bool | Awaitable[bool],
]


class ToolController:
    """协调模型工具调用、权限策略、用户审批和工具执行。"""

    def __init__(
        self,
        registry: ToolRegistry,
        executor: ToolExecutor,
        approval_required_tools: set[str] | None = None,
        approval_handler: ApprovalHandler | None = None,
        permission_policy: ToolPermissionPolicy | None = None,
        approval_context_handler: ApprovalContextHandler | None = None,
    ):
        if not isinstance(registry, ToolRegistry):
            raise TypeError("registry must be a ToolRegistry.")

        if not isinstance(executor, ToolExecutor):
            raise TypeError("executor must be a ToolExecutor.")

        if executor.registry is not registry:
            raise ValueError(
                "ToolExecutor must use the same ToolRegistry."
            )

        if approval_required_tools is None:
            approval_required_tools = set()

        if not isinstance(approval_required_tools, set):
            raise TypeError(
                "approval_required_tools must be a set."
            )

        if any(
            not isinstance(name, str) or not name.strip()
            for name in approval_required_tools
        ):
            raise ValueError(
                "Approval-required tool names must be non-empty strings."
            )

        if (
            approval_handler is not None
            and not callable(approval_handler)
        ):
            raise TypeError("approval_handler must be callable.")

        if (
            permission_policy is not None
            and not isinstance(
                permission_policy,
                ToolPermissionPolicy,
            )
        ):
            raise TypeError(
                "permission_policy must be a ToolPermissionPolicy."
            )

        self.registry = registry
        self.executor = executor

        self.approval_required_tools = set(
            approval_required_tools
        )

        self.approval_handler = approval_handler
        self.approval_context_handler = approval_context_handler
        self._approval_lock = asyncio.Lock()
        self._permission_policy_explicit = permission_policy is not None
        self.permission_policy = permission_policy or ToolPermissionPolicy(
            default_permission=ToolPermission.REQUIRE_APPROVAL,
            tool_permissions={
                name: ToolPermission.REQUIRE_APPROVAL
                for name in self.approval_required_tools
            },
        )

    async def handle_turn(
        self,
        turn: AssistantTurn,
        timeout: float | None = None,
        task_id: str | None = None,
        workspace_dir: str | None = None,
    ) -> list[ToolCallResult]:
        """处理模型一轮响应中的所有工具调用。"""

        if not isinstance(turn, AssistantTurn):
            raise TypeError("turn must be an AssistantTurn.")
        if task_id is not None and (
            not isinstance(task_id, str) or not task_id.strip()
        ):
            raise ValueError("task_id must be a non-empty string or None.")

        results = []

        for call in turn.tool_calls:
            result = await self.handle_call(
                call,
                timeout=timeout,
                task_id=task_id,
                workspace_dir=workspace_dir,
            )
            results.append(result)

        return results

    async def handle_call(
        self,
        call: ToolCall,
        timeout: float | None = None,
        task_id: str | None = None,
        workspace_dir: str | None = None,
    ) -> ToolCallResult:
        """处理单次工具调用。"""

        if not isinstance(call, ToolCall):
            raise TypeError("call must be a ToolCall.")
        if task_id is not None and (
            not isinstance(task_id, str) or not task_id.strip()
        ):
            raise ValueError("task_id must be a non-empty string or None.")

        tool = self.registry.get(call.name)

        if tool is None:
            self.executor.record_control_event(
                call.name,
                "failed",
                f"Tool not found: {call.name}",
                task_id=task_id,
                tool_call_id=call.call_id,
            )
            return ToolCallResult(
                call_id=call.call_id,
                name=call.name,
                status=ToolCallStatus.FAILED,
                error=f"Tool not found: {call.name}",
            )

        if tool.declared_permission == "deny":
            reason = "Tool declares permission=deny; execution rejected."
            self.executor.record_control_event(
                call.name,
                "rejected",
                reason,
                task_id=task_id,
                tool_call_id=call.call_id,
            )
            return ToolCallResult(
                call_id=call.call_id,
                name=call.name,
                status=ToolCallStatus.REJECTED,
                error=reason,
            )

        # 第一层：统一权限策略检查。
        if self.permission_policy is not None:
            decision = self.permission_policy.check(call.name)

            if not decision.allowed:
                self.executor.record_control_event(
                    call.name,
                    "rejected",
                    decision.reason,
                    task_id=task_id,
                    tool_call_id=call.call_id,
                )
                return ToolCallResult(
                    call_id=call.call_id,
                    name=call.name,
                    status=ToolCallStatus.REJECTED,
                    error=decision.reason,
                )

            requires_approval = (
                decision.requires_approval
                or tool.risk_level in {
                    "medium", "high", "critical", "unclassified"
                }
                or tool.declared_permission == "require_approval"
            )

        else:
            # Defensive fallback if a caller later clears the policy.
            requires_approval = True

        # 第二层：用户审批。
        if requires_approval:
            try:
                approved = await self._request_approval(call, tool)
            except Exception as exc:
                error = self.executor.redactor.redact_text(
                    f"Approval handler failed: {type(exc).__name__}: {exc}"
                )
                self.executor.record_control_event(
                    call.name,
                    "failed",
                    error,
                    task_id=task_id,
                    tool_call_id=call.call_id,
                )
                return ToolCallResult(
                    call_id=call.call_id,
                    name=call.name,
                    status=ToolCallStatus.FAILED,
                    error=error,
                )

            if not approved:
                self.executor.record_control_event(
                    call.name,
                    "rejected",
                    "Tool execution was not approved.",
                    task_id=task_id,
                    tool_call_id=call.call_id,
                )
                return ToolCallResult(
                    call_id=call.call_id,
                    name=call.name,
                    status=ToolCallStatus.REJECTED,
                    error="Tool execution was not approved.",
                )

            approval_detail = (
                f"risk={tool.risk_level}; side_effects={tool.side_effects}; "
                f"version={tool.version}; "
                f"timeout_seconds={tool.timeout_seconds}; "
                f"idempotent={tool.idempotent}; "
                f"declared_permission={tool.declared_permission}; "
                f"call_id={call.call_id}"
            )
            audit_persisted = self.executor.record_control_event(
                call.name,
                "approved",
                approval_detail,
                task_id=task_id,
                tool_call_id=call.call_id,
            )
            if not audit_persisted:
                return ToolCallResult(
                    call_id=call.call_id,
                    name=call.name,
                    status=ToolCallStatus.FAILED,
                    error="Approval audit could not be persisted; tool execution was blocked.",
                )

        # 第三层：交给 Executor 执行。
        execution_result = await self.executor.execute(
            name=call.name,
            arguments=call.arguments,
            timeout=timeout,
            task_id=task_id,
            tool_call_id=call.call_id,
            workspace_dir=workspace_dir,
        )

        if execution_result.success:
            return ToolCallResult(
                call_id=call.call_id,
                name=call.name,
                status=ToolCallStatus.SUCCEEDED,
                output=execution_result.output,
            )

        error = (
            execution_result.error
            or "Tool execution failed."
        )

        status = (
            ToolCallStatus.TIMED_OUT
            if error.startswith("Tool execution timed out:")
            else ToolCallStatus.FAILED
        )

        return ToolCallResult(
            call_id=call.call_id,
            name=call.name,
            status=status,
            error=error,
        )

    async def _request_approval(
        self,
        call: ToolCall,
        tool,
    ) -> bool:
        """请求用户审批。没有审批处理器时默认拒绝。"""

        async with self._approval_lock:
            if self.approval_context_handler is not None:
                context = ToolApprovalContext(
                    call=call,
                    description=tool.description,
                    risk_level=tool.risk_level,
                    side_effects=tuple(tool.side_effects),
                    execution_boundary=(
                        "killable_spawned_process"
                        if tool.requires_process_isolation
                        else "in_process_or_worker_thread"
                    ),
                    os_sandbox=SandboxManager().os_sandbox_label(tool),
                    version=tool.version,
                    timeout_seconds=tool.timeout_seconds,
                    idempotent=tool.idempotent,
                    declared_permission=tool.declared_permission,
                )
                decision = self.approval_context_handler(context)
            elif self.approval_handler is not None:
                decision = self.approval_handler(call)
            else:
                return False

            if inspect.isawaitable(decision):
                decision = await decision

        if not isinstance(decision, bool):
            raise TypeError(
                "Approval handler must return a boolean."
            )

        return decision

    def get_approval_required_tools(self) -> set[str]:
        """返回旧版显式配置的审批工具名称。"""

        return set(self.approval_required_tools)
