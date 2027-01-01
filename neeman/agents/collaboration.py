"""Shared task coordination and dependency-aware multi-agent collaboration."""

from __future__ import annotations

import re
import threading
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from neeman.agents.delegation import TaskDelegationManager
from neeman.agents.registry import AgentRegistry
from neeman.tools.audit import AgentAuditRecord, AuditStorage


_KEY_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_SUMMED_OBSERVABILITY_KEYS = (
    "model_calls",
    "model_wait_ms",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "context_compressions",
    "context_tokens_removed",
)


class AgentCoordinationError(RuntimeError):
    """Shared task coordination invariant or audit failure."""


class SharedTaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED = "blocked"


@dataclass
class SharedTask:
    task_id: str
    title: str
    description: str
    created_by: str
    assigned_agent_id: str | None = None
    status: SharedTaskStatus = SharedTaskStatus.PENDING
    depends_on: tuple[str, ...] = ()
    result: str | None = None
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "title": self.title,
            "description": self.description,
            "created_by": self.created_by,
            "assigned_agent_id": self.assigned_agent_id,
            "status": self.status.value,
            "depends_on": list(self.depends_on),
            "result": self.result,
            "error": self.error,
            "metadata": dict(self.metadata),
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


class SharedTaskCoordinator:
    """Thread-safe shared task board with dependency gating and audited claims."""

    def __init__(
        self,
        registry: AgentRegistry,
        *,
        audit_storage: AuditStorage | None = None,
        redactor: Any | None = None,
    ) -> None:
        if not isinstance(registry, AgentRegistry):
            raise TypeError("registry must be an AgentRegistry instance.")
        if audit_storage is not None and not isinstance(audit_storage, AuditStorage):
            raise TypeError("audit_storage must be an AuditStorage or None.")
        if redactor is not None and not callable(getattr(redactor, "redact_text", None)):
            raise TypeError("redactor must provide redact_text or be None.")
        self.registry = registry
        self.audit_storage = audit_storage
        self.redactor = redactor
        self._tasks: dict[str, SharedTask] = {}
        self._lock = threading.RLock()

    def _persist(
        self,
        action: str,
        agent_id: str,
        details: dict[str, Any],
        *,
        task_id: str | None = None,
    ) -> None:
        if self.audit_storage is None:
            return
        safe_details = dict(details)
        if self.redactor is not None:
            safe_details = self.redactor.redact(safe_details)
        self.audit_storage.save_agent_event(
            AgentAuditRecord(
                event_id=str(uuid4()),
                agent_id=agent_id,
                action=action,
                timestamp=datetime.now(timezone.utc),
                task_id=task_id,
                details=safe_details,
            )
        )

    def _redact_text(self, value: str) -> str:
        if self.redactor is None:
            return value
        return self.redactor.redact_text(value)

    def _require_actor(self, agent_id: str, *, allow_system: bool = False) -> str:
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ValueError("agent_id must be a non-empty string.")
        agent_id = agent_id.strip()
        if allow_system and agent_id == "system":
            return agent_id
        self.registry.require(agent_id, active=True)
        return agent_id

    def create_task(
        self,
        title: str,
        description: str,
        *,
        created_by: str,
        assigned_agent_id: str | None = None,
        depends_on: tuple[str, ...] | list[str] = (),
        task_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> SharedTask:
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Shared task title cannot be empty.")
        if not isinstance(description, str) or not description.strip():
            raise ValueError("Shared task description cannot be empty.")
        creator = self._require_actor(created_by, allow_system=True)
        assignee = None
        if assigned_agent_id is not None:
            assignee = self._require_actor(assigned_agent_id)
        if not isinstance(depends_on, (list, tuple)):
            raise TypeError("depends_on must be a list or tuple of task IDs.")
        normalized_deps: list[str] = []
        for dependency in depends_on:
            if not isinstance(dependency, str) or not dependency.strip():
                raise ValueError("depends_on must contain only non-empty task IDs.")
            dependency = dependency.strip()
            if dependency not in normalized_deps:
                normalized_deps.append(dependency)
        if task_id is not None:
            if (
                not isinstance(task_id, str)
                or not task_id.strip()
                or not _KEY_PATTERN.match(task_id.strip())
            ):
                raise ValueError("task_id must match the shared task identifier format.")
            task_id = task_id.strip()
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, dict):
            raise TypeError("metadata must be a dictionary.")
        safe_metadata = (
            self.redactor.redact(dict(metadata))
            if self.redactor is not None
            else dict(metadata)
        )
        safe_title = self._redact_text(title.strip())
        safe_description = self._redact_text(description.strip())

        with self._lock:
            identifier = task_id or str(uuid4())
            if identifier in self._tasks:
                raise AgentCoordinationError(f"Shared task already exists: {identifier}")
            for dependency in normalized_deps:
                if dependency == identifier:
                    raise ValueError("A shared task cannot depend on itself.")
                if dependency not in self._tasks:
                    raise AgentCoordinationError(
                        f"Unknown shared task dependency: {dependency}"
                    )
            now = datetime.now(timezone.utc)
            record = SharedTask(
                task_id=identifier,
                title=safe_title,
                description=safe_description,
                created_by=creator,
                assigned_agent_id=assignee,
                status=SharedTaskStatus.PENDING,
                depends_on=tuple(normalized_deps),
                metadata=safe_metadata,
                created_at=now,
                updated_at=now,
            )
            self._persist(
                "shared_task_created",
                creator,
                {
                    "task_id": identifier,
                    "assigned_agent_id": assignee,
                    "depends_on": normalized_deps,
                    "status": record.status.value,
                },
                task_id=identifier,
            )
            self._tasks[identifier] = record
            return deepcopy(record)

    def claim_task(self, task_id: str, agent_id: str) -> SharedTask:
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("task_id must be a non-empty string.")
        agent_id = self._require_actor(agent_id)
        with self._lock:
            record = self._tasks.get(task_id.strip())
            if record is None:
                raise KeyError(f"Shared task not found: {task_id}")
            if record.status != SharedTaskStatus.PENDING:
                raise AgentCoordinationError(
                    f"Shared task '{record.task_id}' is not pending "
                    f"(status={record.status.value})."
                )
            if (
                record.assigned_agent_id is not None
                and record.assigned_agent_id != agent_id
            ):
                self._persist(
                    "shared_task_denied",
                    agent_id,
                    {
                        "task_id": record.task_id,
                        "reason": "task assigned to another agent",
                        "assigned_agent_id": record.assigned_agent_id,
                    },
                    task_id=record.task_id,
                )
                raise PermissionError(
                    f"Shared task '{record.task_id}' is assigned to "
                    f"'{record.assigned_agent_id}'."
                )
            blocked = [
                dependency
                for dependency in record.depends_on
                if dependency not in self._tasks
                or self._tasks[dependency].status != SharedTaskStatus.COMPLETED
            ]
            if blocked:
                raise AgentCoordinationError(
                    f"Shared task '{record.task_id}' dependencies are not complete: "
                    + ", ".join(blocked)
                )
            self._persist(
                "shared_task_claimed",
                agent_id,
                {"task_id": record.task_id, "status": "running"},
                task_id=record.task_id,
            )
            record.assigned_agent_id = agent_id
            record.status = SharedTaskStatus.RUNNING
            record.updated_at = datetime.now(timezone.utc)
            return deepcopy(record)

    def complete_task(self, task_id: str, agent_id: str, result: str) -> SharedTask:
        if not isinstance(result, str) or not result.strip():
            raise ValueError("Shared task result cannot be empty.")
        return self._finish_task(task_id, agent_id, result, error=None)

    def fail_task(self, task_id: str, agent_id: str, error: str) -> SharedTask:
        if not isinstance(error, str) or not error.strip():
            raise ValueError("Shared task error cannot be empty.")
        return self._finish_task(task_id, agent_id, result=None, error=error)

    def _finish_task(
        self,
        task_id: str,
        agent_id: str,
        result: str | None,
        error: str | None,
    ) -> SharedTask:
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("task_id must be a non-empty string.")
        agent_id = self._require_actor(agent_id)
        with self._lock:
            record = self._tasks.get(task_id.strip())
            if record is None:
                raise KeyError(f"Shared task not found: {task_id}")
            if (
                record.status != SharedTaskStatus.RUNNING
                or record.assigned_agent_id != agent_id
            ):
                self._persist(
                    "shared_task_denied",
                    agent_id,
                    {
                        "task_id": record.task_id,
                        "reason": "task is not running under this agent",
                        "status": record.status.value,
                        "assigned_agent_id": record.assigned_agent_id,
                    },
                    task_id=record.task_id,
                )
                raise PermissionError(
                    f"Shared task '{record.task_id}' is not running under agent '{agent_id}'."
                )
            status = (
                SharedTaskStatus.COMPLETED
                if result is not None
                else SharedTaskStatus.FAILED
            )
            action = (
                "shared_task_completed"
                if result is not None
                else "shared_task_failed"
            )
            safe_result = (
                self._redact_text(result) if result is not None else None
            )
            safe_error = self._redact_text(error) if error is not None else None
            self._persist(
                action,
                agent_id,
                {
                    "task_id": record.task_id,
                    "status": status.value,
                    "result_chars": len(safe_result) if safe_result else 0,
                    "error": safe_error,
                },
                task_id=record.task_id,
            )
            record.status = status
            record.result = safe_result
            record.error = safe_error
            record.updated_at = datetime.now(timezone.utc)
            return deepcopy(record)

    def release_task(
        self, task_id: str, agent_id: str, reason: str | None = None
    ) -> SharedTask:
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("task_id must be a non-empty string.")
        agent_id = self._require_actor(agent_id)
        with self._lock:
            record = self._tasks.get(task_id.strip())
            if record is None:
                raise KeyError(f"Shared task not found: {task_id}")
            if (
                record.status != SharedTaskStatus.RUNNING
                or record.assigned_agent_id != agent_id
            ):
                raise PermissionError(
                    f"Shared task '{record.task_id}' is not running under agent '{agent_id}'."
                )
            self._persist(
                "shared_task_released",
                agent_id,
                {
                    "task_id": record.task_id,
                    "reason": reason,
                    "status": "pending",
                },
                task_id=record.task_id,
            )
            record.status = SharedTaskStatus.PENDING
            record.assigned_agent_id = None
            record.updated_at = datetime.now(timezone.utc)
            return deepcopy(record)

    def get_task(self, task_id: str) -> SharedTask:
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("task_id must be a non-empty string.")
        with self._lock:
            record = self._tasks.get(task_id.strip())
            if record is None:
                raise KeyError(f"Shared task not found: {task_id}")
            return deepcopy(record)

    def list_tasks(
        self,
        *,
        status: str | SharedTaskStatus | None = None,
        agent_id: str | None = None,
    ) -> list[SharedTask]:
        target_status = None
        if status is not None:
            try:
                target_status = SharedTaskStatus(status)
            except ValueError as exc:
                raise ValueError(f"Invalid shared task status: {status}") from exc
        with self._lock:
            records = list(self._tasks.values())
        if target_status is not None:
            records = [record for record in records if record.status == target_status]
        if agent_id is not None:
            records = [
                record
                for record in records
                if record.assigned_agent_id == agent_id
            ]
        return [
            deepcopy(record)
            for record in sorted(records, key=lambda item: item.created_at)
        ]


@dataclass(frozen=True)
class CollaborationAssignment:
    key: str
    title: str
    description: str
    agent_id: str
    depends_on: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not _KEY_PATTERN.match(self.key):
            raise ValueError(
                "Assignment key must start with a letter and contain only "
                "letters, digits, '_', '.', or '-' (max 64 chars)."
            )
        for field_name in ("title", "description", "agent_id"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-empty string.")
        if not isinstance(self.depends_on, (list, tuple)):
            raise TypeError("depends_on must be a list or tuple of assignment keys.")
        normalized: list[str] = []
        for dependency in self.depends_on:
            if not isinstance(dependency, str) or not dependency.strip():
                raise ValueError("depends_on must contain only non-empty strings.")
            dependency = dependency.strip()
            if dependency == self.key:
                raise ValueError("An assignment cannot depend on itself.")
            if dependency not in normalized:
                normalized.append(dependency)
        object.__setattr__(self, "depends_on", tuple(normalized))


@dataclass
class CollaborationResult:
    collaboration_id: str
    goal: str
    success: bool
    tasks: list[dict[str, Any]]
    outputs: dict[str, str]
    observability: dict[str, Any]
    error: str | None = None
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    finished_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "collaboration_id": self.collaboration_id,
            "goal": self.goal,
            "success": self.success,
            "tasks": list(self.tasks),
            "outputs": dict(self.outputs),
            "observability": dict(self.observability),
            "error": self.error,
            "started_at": self.started_at.isoformat(),
            "finished_at": (
                self.finished_at.isoformat() if self.finished_at is not None else None
            ),
        }


class AgentCollaboration:
    """Dependency-aware collaboration orchestrator over shared tasks and delegation."""

    def __init__(
        self,
        delegation_manager: TaskDelegationManager,
        coordinator: SharedTaskCoordinator,
        *,
        max_tasks: int = 32,
    ) -> None:
        if not isinstance(delegation_manager, TaskDelegationManager):
            raise TypeError(
                "delegation_manager must be a TaskDelegationManager instance."
            )
        if not isinstance(coordinator, SharedTaskCoordinator):
            raise TypeError("coordinator must be a SharedTaskCoordinator instance.")
        if isinstance(max_tasks, bool) or not isinstance(max_tasks, int) or max_tasks < 1:
            raise ValueError("max_tasks must be a positive integer.")
        self.delegation_manager = delegation_manager
        self.coordinator = coordinator
        self.max_tasks = max_tasks

    async def run(
        self,
        goal: str,
        assignments: list[CollaborationAssignment] | tuple[CollaborationAssignment, ...],
        *,
        created_by: str = "system",
    ) -> CollaborationResult:
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("Collaboration goal cannot be empty.")
        if not isinstance(assignments, (list, tuple)) or not assignments:
            raise ValueError("Collaboration requires at least one assignment.")
        if len(assignments) > self.max_tasks:
            raise ValueError(
                f"Collaboration cannot exceed {self.max_tasks} assignments."
            )
        for assignment in assignments:
            if not isinstance(assignment, CollaborationAssignment):
                raise TypeError(
                    "assignments must contain CollaborationAssignment instances."
                )
        keys = [assignment.key for assignment in assignments]
        if len(set(keys)) != len(keys):
            raise ValueError("Collaboration assignment keys must be unique.")
        key_set = set(keys)
        for assignment in assignments:
            unknown = set(assignment.depends_on) - key_set
            if unknown:
                raise ValueError(
                    f"Assignment '{assignment.key}' references unknown dependencies: "
                    + ", ".join(sorted(unknown))
                )
        ordered = _topological_order(assignments)
        if created_by != "system":
            self.coordinator.registry.require(created_by, active=True)
        for assignment in assignments:
            self.coordinator.registry.require(assignment.agent_id, active=True)

        collaboration_id = str(uuid4())
        started_at = datetime.now(timezone.utc)
        key_to_task_id = {
            assignment.key: f"collab-{uuid4().hex}" for assignment in assignments
        }
        try:
            for assignment in ordered:
                self.coordinator.create_task(
                    assignment.title,
                    assignment.description,
                    created_by=created_by,
                    assigned_agent_id=assignment.agent_id,
                    depends_on=tuple(
                        key_to_task_id[dependency]
                        for dependency in assignment.depends_on
                    ),
                    task_id=key_to_task_id[assignment.key],
                    metadata={
                        "collaboration_id": collaboration_id,
                        "assignment_key": assignment.key,
                        "goal": goal,
                    },
                )
        except Exception as exc:
            raise AgentCoordinationError(
                f"Failed to create shared collaboration tasks: {exc}"
            ) from exc

        outputs: dict[str, str] = {}
        observability: dict[str, Any] = {
            key: 0 for key in _SUMMED_OBSERVABILITY_KEYS
        }
        observability["delegated_tasks"] = 0
        success = True
        error: str | None = None
        from_agent_id = None if created_by == "system" else created_by

        for assignment in ordered:
            task_id = key_to_task_id[assignment.key]
            try:
                self.coordinator.claim_task(task_id, assignment.agent_id)
            except Exception as exc:
                error = f"Assignment '{assignment.key}' could not be claimed: {exc}"
                success = False
                break
            context_parts: list[str] = []
            for dependency in assignment.depends_on:
                dependency_result = outputs.get(dependency)
                if dependency_result:
                    context_parts.append(
                        f"[{dependency}]\n{dependency_result[:2000]}"
                    )
            context_text = "\n\n".join(context_parts) or None
            try:
                record = await self.delegation_manager.delegate(
                    from_agent_id=from_agent_id,
                    to_agent_id=assignment.agent_id,
                    goal=assignment.description,
                    context=context_text,
                    parent_task_id=task_id,
                )
            except Exception as exc:
                failure = f"Delegation failed: {exc}"
                self.coordinator.fail_task(
                    task_id, assignment.agent_id, failure
                )
                success = False
                error = f"Assignment '{assignment.key}' failed: {failure}"
                break
            observability["delegated_tasks"] = (
                int(observability.get("delegated_tasks", 0)) + 1
            )
            for key in _SUMMED_OBSERVABILITY_KEYS:
                value = record.observability.get(key)
                if (
                    isinstance(value, (int, float))
                    and not isinstance(value, bool)
                ):
                    observability[key] = observability.get(key, 0) + value
            if record.status == "completed":
                output = (record.output or "").strip() or "(no output)"
                outputs[assignment.key] = output
                self.coordinator.complete_task(
                    task_id, assignment.agent_id, output
                )
            else:
                failure = record.error or "Delegated task failed."
                self.coordinator.fail_task(
                    task_id, assignment.agent_id, failure
                )
                success = False
                error = f"Assignment '{assignment.key}' failed: {failure}"
                break

        tasks = [
            self.coordinator.get_task(key_to_task_id[assignment.key]).to_dict()
            for assignment in assignments
        ]
        finished_at = datetime.now(timezone.utc)
        return CollaborationResult(
            collaboration_id=collaboration_id,
            goal=goal.strip(),
            success=success,
            tasks=tasks,
            outputs=outputs,
            observability=observability,
            error=error,
            started_at=started_at,
            finished_at=finished_at,
        )


def _topological_order(
    assignments: list[CollaborationAssignment]
    | tuple[CollaborationAssignment, ...],
) -> list[CollaborationAssignment]:
    remaining = list(assignments)
    ordered: list[CollaborationAssignment] = []
    done: set[str] = set()
    while remaining:
        progressed = False
        for assignment in list(remaining):
            if all(dependency in done for dependency in assignment.depends_on):
                ordered.append(assignment)
                done.add(assignment.key)
                remaining.remove(assignment)
                progressed = True
        if not progressed:
            raise ValueError("Collaboration assignments contain a dependency cycle.")
    return ordered
