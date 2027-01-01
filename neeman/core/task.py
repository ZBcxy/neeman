from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from uuid import uuid4
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from neeman.planning.models import ExecutionPlan


class TaskStatus(str, Enum):
    CREATED = "created"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class AgentTask:
    goal: str
    task_id: str = field(default_factory=lambda: str(uuid4()))
    status: TaskStatus = TaskStatus.CREATED
    result: str | None = None
    error: str | None = None
    created_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    updated_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    plan: ExecutionPlan | None = None
    replan_count: int = 0
    plan_approval: dict[str, Any] = field(default_factory=dict)
    observations: list[dict[str, Any]] = field(default_factory=list)
    observability: dict[str, Any] = field(default_factory=lambda: {
        "model_calls": 0, "model_wait_ms": 0.0, "input_tokens": 0,
        "output_tokens": 0, "total_tokens": 0, "cache_read_tokens": 0,
        "cache_creation_tokens": 0,
        "cache_hit_rate": None, "context_compressions": 0,
        "context_tokens_removed": 0,
    })

    def __post_init__(self) -> None:
        if not isinstance(self.goal, str) or not self.goal.strip():
            raise ValueError("Task goal cannot be empty.")
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("Task ID cannot be empty.")
        if not isinstance(self.observations, list) or any(
            not isinstance(item, dict) for item in self.observations
        ):
            raise TypeError("observations must be a list of dictionaries.")
        if not isinstance(self.observability, dict):
            raise TypeError("observability must be a dictionary.")
        if not isinstance(self.plan_approval, dict):
            raise TypeError("plan_approval must be a dictionary.")
        if (
            isinstance(self.replan_count, bool)
            or not isinstance(self.replan_count, int)
            or self.replan_count < 0
        ):
            raise ValueError("replan_count must be a non-negative integer.")

    def set_status(self, status: TaskStatus) -> None:
        if not isinstance(status, TaskStatus):
            raise TypeError("status must be a TaskStatus.")
        self.status = status
        self.updated_at = datetime.now(timezone.utc)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "goal": self.goal,
            "status": self.status.value,
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "plan": self.plan.to_dict() if self.plan is not None else None,
            "replan_count": self.replan_count,
            "plan_approval": dict(self.plan_approval),
            "observations": list(self.observations),
            "observability": dict(self.observability),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AgentTask":
        if not isinstance(data, dict):
            raise TypeError("Task data must be a dictionary.")
        from neeman.planning.models import ExecutionPlan

        plan_data = data.get("plan")
        observability = dict(data.get("observability", {}))
        observability_defaults = {
            "model_calls": 0,
            "model_wait_ms": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
            "cache_hit_rate": None,
            "context_compressions": 0,
            "context_tokens_removed": 0,
        }
        for key, value in observability_defaults.items():
            observability.setdefault(key, value)
        input_tokens = observability.get("input_tokens", 0)
        cache_read_tokens = observability.get("cache_read_tokens", 0)
        if (
            isinstance(input_tokens, int) and not isinstance(input_tokens, bool)
            and input_tokens > 0
            and isinstance(cache_read_tokens, int)
            and not isinstance(cache_read_tokens, bool)
            and 0 <= cache_read_tokens <= input_tokens
        ):
            observability["cache_hit_rate"] = cache_read_tokens / input_tokens
        return cls(
            task_id=data["task_id"],
            goal=data["goal"],
            status=TaskStatus(data.get("status", "created")),
            result=data.get("result"),
            error=data.get("error"),
            created_at=datetime.fromisoformat(data["created_at"])
            if data.get("created_at") else datetime.now(timezone.utc),
            updated_at=datetime.fromisoformat(data["updated_at"])
            if data.get("updated_at") else datetime.now(timezone.utc),
            plan=ExecutionPlan.from_dict(plan_data) if plan_data else None,
            replan_count=data.get("replan_count", 0),
            plan_approval=dict(data.get("plan_approval", {})),
            observations=list(data.get("observations", [])),
            observability=observability,
        )
