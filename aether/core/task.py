
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from uuid import uuid4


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

    task_id: str = field(
        default_factory=lambda: str(uuid4())
    )

    status: TaskStatus = TaskStatus.CREATED

    result: str | None = None
    error: str | None = None

    created_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )

    updated_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )

    def set_status(self, status: TaskStatus):
        self.status = status
        self.updated_at = datetime.now(timezone.utc)
