"""Task monitoring service shared by CLI, Desktop, Web and API surfaces."""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime, timezone
from typing import Any

from neeman.core.runtime import AgentRuntime
from neeman.core.task import AgentTask, TaskStatus
from neeman.logging.redactor import SecretRedactor
from neeman.planning.models import PlanStepStatus
from neeman.tools.audit import AuditStorage

from .errors import ApplicationError, ConflictError, NotFoundError, ValidationError


class TaskMonitoringService:
    """Single authorized path to create, run, approve and inspect tasks."""

    def __init__(
        self,
        runtime: AgentRuntime,
        *,
        audit_storage: AuditStorage | None = None,
        redactor: SecretRedactor | None = None,
    ) -> None:
        if not isinstance(runtime, AgentRuntime):
            raise TypeError("runtime must be an AgentRuntime instance.")
        if audit_storage is not None and not isinstance(
            audit_storage, AuditStorage
        ):
            raise TypeError("audit_storage must be an AuditStorage or None.")
        if redactor is not None and not isinstance(redactor, SecretRedactor):
            raise TypeError("redactor must be a SecretRedactor instance or None.")
        self.runtime = runtime
        self.audit_storage = (
            audit_storage if audit_storage is not None else runtime.audit_storage
        )
        self.redactor = redactor or runtime.redactor
        self._lock = threading.RLock()
        self._running_task_id: str | None = None
        self._active_loop: asyncio.AbstractEventLoop | None = None
        self._active_async_task: asyncio.Task[Any] | None = None
        self._threads: dict[str, threading.Thread] = {}
        self._background_errors: dict[str, str] = {}

    @property
    def running_task_id(self) -> str | None:
        with self._lock:
            return self._running_task_id

    def is_running(self, task_id: str | None = None) -> bool:
        with self._lock:
            if task_id is None:
                return self._running_task_id is not None
            thread = self._threads.get(task_id)
            return self._running_task_id == task_id or (
                thread is not None and thread.is_alive()
            )

    def _require_task(self, task_id: str) -> AgentTask:
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValidationError("Task ID cannot be empty.")
        task_id = task_id.strip()
        task = self.runtime.get_task(task_id)
        if task is not None:
            return task
        if self.runtime.task_storage is None:
            raise NotFoundError(f"Task not found: {task_id}")
        try:
            return self.runtime.load_task(task_id)
        except ValueError as exc:
            raise NotFoundError(str(exc)) from exc
        except RuntimeError as exc:
            raise ConflictError(str(exc)) from exc

    def _summary(self, task: AgentTask) -> dict[str, Any]:
        plan_summary = None
        if task.plan is not None:
            completed = sum(
                step.status == PlanStepStatus.COMPLETED
                for step in task.plan.steps
            )
            plan_summary = {
                "plan_id": task.plan.plan_id,
                "revision": task.plan.revision,
                "status": task.plan.status.value,
                "step_count": len(task.plan.steps),
                "completed_steps": completed,
            }
        approval_state = None
        if task.plan_approval:
            approval_state = {
                "state": task.plan_approval.get("state"),
                "decision": task.plan_approval.get("decision"),
                "revision": task.plan_approval.get("revision"),
            }
        payload = {
            "task_id": task.task_id,
            "goal": task.goal,
            "status": task.status.value,
            "created_at": task.created_at.isoformat(),
            "updated_at": task.updated_at.isoformat(),
            "plan": plan_summary,
            "plan_approval": approval_state,
            "observability": dict(task.observability),
            "running": self.is_running(task.task_id),
        }
        return self.redactor.redact(payload)

    def _full_snapshot(self, task: AgentTask) -> dict[str, Any]:
        payload = task.to_dict()
        payload["running"] = self.is_running(task.task_id)
        with self._lock:
            background_error = self._background_errors.get(task.task_id)
        if background_error:
            payload["last_execution_error"] = background_error
        return self.redactor.redact(payload)

    def list_tasks(self) -> list[dict[str, Any]]:
        tasks = self.runtime.list_tasks()
        tasks = sorted(
            tasks,
            key=lambda item: item.updated_at,
            reverse=True,
        )
        return [self._summary(task) for task in tasks]

    def get_task_detail(self, task_id: str) -> dict[str, Any]:
        task = self._require_task(task_id)
        payload = self._full_snapshot(task)
        records: list[dict[str, Any]] = []
        if self.audit_storage is not None:
            records = [
                self.redactor.redact(record.to_dict())
                for record in self.audit_storage.list_records(
                    task_id=task.task_id,
                    limit=200,
                )
            ]
        payload["audit_records"] = records
        return payload

    def task_audit(
        self,
        task_id: str,
        *,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        task = self._require_task(task_id)
        if self.audit_storage is None:
            return []
        return [
            self.redactor.redact(record.to_dict())
            for record in self.audit_storage.list_records(
                task_id=task.task_id,
                limit=limit,
            )
        ]

    async def create_task(self, goal: str) -> dict[str, Any]:
        try:
            task = await self.runtime.create_task(goal)
        except (ValueError, TypeError) as exc:
            raise ValidationError(str(exc)) from exc
        return self._full_snapshot(task)

    def _require_runnable(self, task: AgentTask) -> None:
        if self.is_running(task.task_id) or task.status == TaskStatus.RUNNING:
            raise ConflictError(
                f"Task is already executing: {task.task_id}"
            )
        if task.status == TaskStatus.WAITING_APPROVAL:
            raise ConflictError(
                "Task is waiting for plan approval. Approve it before resuming."
            )
        if task.status not in {TaskStatus.CREATED, TaskStatus.PAUSED}:
            raise ConflictError(
                f"Task cannot run from status: {task.status.value}"
            )
        if task.plan is not None and any(
            step.status == PlanStepStatus.INTERRUPTED
            for step in task.plan.steps
        ):
            raise ConflictError(
                "Task contains interrupted steps. Reconcile them with "
                "resolve_interrupted_step() before resuming."
            )

    def _claim_execution(self, task_id: str) -> None:
        with self._lock:
            if self._running_task_id is not None:
                raise ConflictError(
                    "Another task is currently executing: "
                    f"{self._running_task_id}"
                )
            self._running_task_id = task_id
            self._active_loop = None
            self._active_async_task = None
            self._background_errors.pop(task_id, None)

    def _release_execution(self, task_id: str) -> None:
        with self._lock:
            if self._running_task_id == task_id:
                self._running_task_id = None
            self._active_loop = None
            self._active_async_task = None

    async def _execute_claimed(self, task_id: str) -> dict[str, Any]:
        task = self._require_task(task_id)
        try:
            loop = asyncio.get_running_loop()
            current = asyncio.current_task()
            with self._lock:
                self._active_loop = loop
                self._active_async_task = current
            async for _chunk in self.runtime.run_task_stream(task_id):
                pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            current_task = self.runtime.get_task(task_id) or task
            if current_task.status == TaskStatus.FAILED:
                raise ApplicationError(
                    f"Task failed: {current_task.error or exc}",
                    code="task_failed",
                    status_code=422,
                ) from exc
            if current_task.status == TaskStatus.PAUSED:
                raise ApplicationError(
                    f"Task paused: {current_task.error or exc}",
                    code="task_paused",
                    status_code=409,
                ) from exc
            if isinstance(exc, ValueError):
                raise ValidationError(str(exc)) from exc
            if isinstance(exc, RuntimeError):
                raise ConflictError(str(exc)) from exc
            raise
        finally:
            self._release_execution(task_id)
        return self._full_snapshot(self._require_task(task_id))

    async def run_task(self, task_id: str) -> dict[str, Any]:
        """Run one task to completion, waiting for approval, or interruption."""
        task = self._require_task(task_id)
        self._require_runnable(task)
        self._claim_execution(task.task_id)
        try:
            return await self._execute_claimed(task.task_id)
        except asyncio.CancelledError:
            self._release_execution(task.task_id)
            raise
        except Exception:
            self._release_execution(task.task_id)
            raise

    def _background_worker(self, task_id: str) -> None:
        try:
            asyncio.run(self._execute_claimed(task_id))
        except BaseException as exc:  # noqa: BLE001 - boundary captures all errors
            if isinstance(exc, asyncio.CancelledError):
                message = (
                    "Execution was cancelled; inspect and reconcile any "
                    "interrupted steps before resuming."
                )
            else:
                message = self.redactor.redact_text(
                    str(exc) or type(exc).__name__
                )
            with self._lock:
                self._background_errors[task_id] = message

    def start_task(self, task_id: str) -> dict[str, Any]:
        """Start one task in a tracked background thread."""
        task = self._require_task(task_id)
        self._require_runnable(task)
        self._claim_execution(task.task_id)
        thread = threading.Thread(
            target=self._background_worker,
            args=(task.task_id,),
            name=f"neeman-task-{task.task_id[:8]}",
            daemon=True,
        )
        with self._lock:
            self._threads[task.task_id] = thread
        try:
            thread.start()
        except Exception:
            self._release_execution(task.task_id)
            raise
        return self._full_snapshot(task)

    def wait_task(
        self,
        task_id: str,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Wait for a background task thread and return its snapshot."""
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or timeout < 0
        ):
            raise ValueError("timeout must be a non-negative number or None.")
        task = self._require_task(task_id)
        with self._lock:
            thread = self._threads.get(task.task_id)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        return self._full_snapshot(self._require_task(task.task_id))

    def _call_runtime(self, func: Any, *args: Any, **kwargs: Any) -> AgentTask:
        try:
            return func(*args, **kwargs)
        except (ValueError, TypeError) as exc:
            message = str(exc)
            if "not found" in message.lower():
                raise NotFoundError(message) from exc
            raise ValidationError(message) from exc
        except RuntimeError as exc:
            raise ConflictError(str(exc)) from exc

    def approve_task(self, task_id: str) -> dict[str, Any]:
        task = self._require_task(task_id)
        approved = self._call_runtime(self.runtime.approve_plan, task.task_id)
        return self._full_snapshot(approved)

    def reject_task(
        self,
        task_id: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        task = self._require_task(task_id)
        rejected = self._call_runtime(
            self.runtime.reject_plan, task.task_id, reason
        )
        return self._full_snapshot(rejected)

    def revise_task_step(
        self,
        task_id: str,
        step_id: str,
        description: str,
    ) -> dict[str, Any]:
        task = self._require_task(task_id)
        revised = self._call_runtime(
            self.runtime.revise_plan_step,
            task.task_id,
            step_id,
            description,
        )
        return self._full_snapshot(revised)

    def resolve_interrupted_step(
        self,
        task_id: str,
        step_id: str,
        *,
        completed: bool,
        result: str | None = None,
    ) -> dict[str, Any]:
        task = self._require_task(task_id)
        resolved = self._call_runtime(
            self.runtime.resolve_interrupted_step,
            task.task_id,
            step_id,
            completed,
            result,
        )
        return self._full_snapshot(resolved)

    def cancel_task(
        self,
        task_id: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        task = self._require_task(task_id)
        with self._lock:
            running_here = self._running_task_id == task.task_id
            thread = self._threads.get(task.task_id)
        if running_here or task.status == TaskStatus.RUNNING:
            if not running_here:
                raise ConflictError(
                    "Task is running outside the application executor and "
                    "cannot be cancelled safely."
                )
            deadline = time.monotonic() + 2.0
            loop = None
            async_task = None
            while time.monotonic() < deadline:
                with self._lock:
                    loop = self._active_loop
                    async_task = self._active_async_task
                if loop is not None and async_task is not None:
                    break
                if not self.is_running(task.task_id):
                    break
                time.sleep(0.01)
            if loop is not None and async_task is not None:
                loop.call_soon_threadsafe(async_task.cancel)
                if thread is not None:
                    thread.join(timeout=5.0)
                    if thread.is_alive():
                        raise ConflictError(
                            "Cancellation requested; task is still stopping."
                        )
                return self._full_snapshot(self._require_task(task.task_id))
            with self._lock:
                current = self._require_task(task.task_id)
            if current.status == TaskStatus.RUNNING:
                raise ConflictError(
                    "Running task could not be signalled for cancellation."
                )
            task = current

        cancelled = self._call_runtime(
            self.runtime.cancel_task, task.task_id, reason
        )
        return self._full_snapshot(cancelled)

    def close(self, timeout: float = 5.0) -> None:
        """Cancel an active background execution and wait for exit."""
        with self._lock:
            running = self._running_task_id
            loop = self._active_loop
            async_task = self._active_async_task
            threads = list(self._threads.values())
        if running is not None and loop is not None and async_task is not None:
            try:
                loop.call_soon_threadsafe(async_task.cancel)
            except RuntimeError:
                pass
        for thread in threads:
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=timeout)
