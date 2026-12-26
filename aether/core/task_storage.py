from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from threading import RLock

from aether.core.task import AgentTask
from aether.logging.redactor import SecretRedactor


class TaskStorage:
    """SQLite persistence for resumable AgentTask execution state."""

    def __init__(
        self,
        db_path: str | Path,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self.db_path = str(db_path)
        if redactor is not None and not isinstance(redactor, SecretRedactor):
            raise TypeError("redactor must be a SecretRedactor instance.")
        self.redactor = redactor
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._connection = sqlite3.connect(
            self.db_path,
            timeout=10.0,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        if self.db_path != ":memory:":
            self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_tasks (
                task_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                payload TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_tasks_updated_at "
            "ON agent_tasks(updated_at)"
        )
        self._connection.commit()

    def save(self, task: AgentTask) -> None:
        if not isinstance(task, AgentTask):
            raise TypeError("Expected an AgentTask instance.")
        data = task.to_dict()
        if self.redactor is not None:
            data = self.redactor.redact(data)
        payload = json.dumps(data, ensure_ascii=False)
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO agent_tasks (
                    task_id, status, created_at, updated_at, payload
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    status=excluded.status,
                    updated_at=excluded.updated_at,
                    payload=excluded.payload
                """,
                (
                    task.task_id,
                    task.status.value,
                    task.created_at.isoformat(),
                    task.updated_at.isoformat(),
                    payload,
                ),
            )

    def get(self, task_id: str) -> AgentTask | None:
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("task_id cannot be empty.")
        with self._lock:
            row = self._connection.execute(
                "SELECT payload FROM agent_tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
        return AgentTask.from_dict(json.loads(row["payload"])) if row else None

    def list_tasks(self, limit: int = 100) -> list[AgentTask]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        with self._lock:
            rows = self._connection.execute(
                "SELECT payload FROM agent_tasks "
                "ORDER BY updated_at DESC, task_id LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            AgentTask.from_dict(json.loads(row["payload"]))
            for row in rows
        ]

    def delete(self, task_id: str) -> bool:
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "DELETE FROM agent_tasks WHERE task_id = ?",
                (task_id,),
            )
        return cursor.rowcount > 0

    def close(self) -> None:
        with self._lock:
            self._connection.close()
