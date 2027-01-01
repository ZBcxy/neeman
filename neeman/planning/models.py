from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from uuid import uuid4
from typing import Any


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class DirectResponse:
    """A direct conversational reply that needs no planning or approval."""

    goal: str
    content: str

    def __post_init__(self) -> None:
        if not isinstance(self.goal, str) or not self.goal.strip():
            raise ValueError("Direct response goal cannot be empty.")
        if not isinstance(self.content, str) or not self.content.strip():
            raise ValueError("Direct response content cannot be empty.")

    def to_dict(self) -> dict[str, str]:
        return {"goal": self.goal, "content": self.content}


class PlanStatus(str, Enum):
    DRAFT = "draft"
    READY = "ready"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PlanStepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass
class PlanStep:
    description: str
    step_id: str = field(default_factory=lambda: str(uuid4()))
    depends_on: list[str] = field(default_factory=list)
    status: PlanStepStatus = PlanStepStatus.PENDING
    result: str | None = None
    error: str | None = None
    evidence: list[dict[str, Any]] = field(default_factory=list)
    attempts: int = 0
    max_attempts: int = 2
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        if not isinstance(self.step_id, str) or not self.step_id.strip():
            raise ValueError("Plan step ID cannot be empty.")
        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError("Plan step description cannot be empty.")
        if not isinstance(self.depends_on, list) or any(
            not isinstance(item, str) or not item.strip()
            for item in self.depends_on
        ):
            raise TypeError("depends_on must be a list of non-empty IDs.")
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError("Duplicate plan step dependencies.")
        if self.step_id in self.depends_on:
            raise ValueError("A plan step cannot depend on itself.")
        if not isinstance(self.status, PlanStepStatus):
            raise TypeError("status must be a PlanStepStatus.")
        if not isinstance(self.evidence, list) or any(
            not isinstance(item, dict) for item in self.evidence
        ):
            raise TypeError("evidence must be a list of dictionaries.")
        if (
            isinstance(self.max_attempts, bool)
            or not isinstance(self.max_attempts, int)
            or self.max_attempts < 1
        ):
            raise ValueError("max_attempts must be a positive integer.")
        if (
            isinstance(self.attempts, bool)
            or not isinstance(self.attempts, int)
            or self.attempts < 0
            or self.attempts > self.max_attempts
        ):
            raise ValueError("attempts must be between zero and max_attempts.")

    def set_status(self, status: PlanStepStatus) -> None:
        if not isinstance(status, PlanStepStatus):
            raise TypeError("status must be a PlanStepStatus.")
        self.status = status
        self.updated_at = utc_now()

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "description": self.description,
            "depends_on": list(self.depends_on),
            "status": self.status.value,
            "result": self.result,
            "error": self.error,
            "evidence": list(self.evidence),
            "attempts": self.attempts,
            "max_attempts": self.max_attempts,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlanStep":
        if not isinstance(data, dict):
            raise TypeError("Plan step data must be a dictionary.")
        return cls(
            step_id=data["step_id"],
            description=data["description"],
            depends_on=list(data.get("depends_on", [])),
            status=PlanStepStatus(data.get("status", "pending")),
            result=data.get("result"),
            error=data.get("error"),
            evidence=list(data.get("evidence", [])),
            attempts=data.get("attempts", 0),
            max_attempts=data.get("max_attempts", 2),
            created_at=datetime.fromisoformat(data["created_at"])
            if data.get("created_at") else utc_now(),
            updated_at=datetime.fromisoformat(data["updated_at"])
            if data.get("updated_at") else utc_now(),
        )


@dataclass
class ExecutionPlan:
    goal: str
    steps: list[PlanStep]
    plan_id: str = field(default_factory=lambda: str(uuid4()))
    revision: int = 1
    status: PlanStatus = PlanStatus.DRAFT
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        if not isinstance(self.plan_id, str) or not self.plan_id.strip():
            raise ValueError("Plan ID cannot be empty.")
        if not isinstance(self.goal, str) or not self.goal.strip():
            raise ValueError("Plan goal cannot be empty.")
        if not isinstance(self.steps, list) or not self.steps:
            raise ValueError("A plan must contain at least one step.")
        if any(not isinstance(step, PlanStep) for step in self.steps):
            raise TypeError("steps must contain PlanStep instances.")
        if not isinstance(self.status, PlanStatus):
            raise TypeError("status must be a PlanStatus.")
        if (
            isinstance(self.revision, bool)
            or not isinstance(self.revision, int)
            or self.revision < 1
        ):
            raise ValueError("revision must be a positive integer.")
        self.validate_dependencies()

    def validate_dependencies(self) -> None:
        by_id = {step.step_id: step for step in self.steps}
        if len(by_id) != len(self.steps):
            raise ValueError("Plan step IDs must be unique.")
        for step in self.steps:
            missing = set(step.depends_on) - set(by_id)
            if missing:
                raise ValueError(
                    f"Unknown dependencies for step {step.step_id}: {sorted(missing)}"
                )
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(step_id: str) -> None:
            if step_id in visiting:
                raise ValueError("Plan dependencies contain a cycle.")
            if step_id in visited:
                return
            visiting.add(step_id)
            for dependency in by_id[step_id].depends_on:
                visit(dependency)
            visiting.remove(step_id)
            visited.add(step_id)

        for step_id in by_id:
            visit(step_id)

    def ready_steps(self) -> list[PlanStep]:
        completed = {
            step.step_id for step in self.steps
            if step.status in {
                PlanStepStatus.COMPLETED,
                PlanStepStatus.SKIPPED,
            }
        }
        return [
            step for step in self.steps
            if step.status == PlanStepStatus.PENDING
            and set(step.depends_on).issubset(completed)
        ]

    @property
    def is_complete(self) -> bool:
        return all(
            step.status in {PlanStepStatus.COMPLETED, PlanStepStatus.SKIPPED}
            for step in self.steps
        )

    @property
    def has_failed_steps(self) -> bool:
        return any(step.status == PlanStepStatus.FAILED for step in self.steps)

    def set_status(self, status: PlanStatus) -> None:
        if not isinstance(status, PlanStatus):
            raise TypeError("status must be a PlanStatus.")
        self.status = status
        self.updated_at = utc_now()

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "goal": self.goal,
            "revision": self.revision,
            "status": self.status.value,
            "steps": [step.to_dict() for step in self.steps],
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExecutionPlan":
        if not isinstance(data, dict):
            raise TypeError("Execution plan data must be a dictionary.")
        return cls(
            plan_id=data["plan_id"],
            goal=data["goal"],
            revision=data.get("revision", 1),
            status=PlanStatus(data.get("status", "draft")),
            steps=[PlanStep.from_dict(item) for item in data["steps"]],
            created_at=datetime.fromisoformat(data["created_at"])
            if data.get("created_at") else utc_now(),
            updated_at=datetime.fromisoformat(data["updated_at"])
            if data.get("updated_at") else utc_now(),
        )
