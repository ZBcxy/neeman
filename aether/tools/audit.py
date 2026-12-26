
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from typing import Any


@dataclass
class AuditRecord:
    """工具执行审计记录。"""

    execution_id: str
    tool_name: str
    started_at: datetime
    finished_at: datetime
    duration_seconds: float
    status: str
    error: str | None = None
    task_id: str | None = None
    tool_call_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "execution_id": self.execution_id,
            "tool_name": self.tool_name,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "duration_seconds": self.duration_seconds,
            "status": self.status,
            "error": self.error,
            "task_id": self.task_id,
            "tool_call_id": self.tool_call_id,
        }


class AuditStorage:
    """SQLite 工具执行审计存储。"""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self._memory_uri = None
        self._anchor_connection = None

        if str(db_path) == ":memory:":
            self._memory_uri = (
                f"file:aether_audit_{uuid4().hex}?mode=memory&cache=shared"
            )
            self._anchor_connection = sqlite3.connect(
                self._memory_uri,
                uri=True,
                timeout=10.0,
            )

        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(
                parents=True,
                exist_ok=True,
            )

        self._initialize_database()

    def _connect(self) -> sqlite3.Connection:
        if self._memory_uri is not None:
            connection = sqlite3.connect(
                self._memory_uri,
                uri=True,
                timeout=10.0,
            )
        else:
            connection = sqlite3.connect(
                str(self.db_path),
                timeout=10.0,
            )
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _connection(self):
        """确保每次数据库操作都释放独立连接。"""
        connection = self._connect()
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def close(self) -> None:
        """释放共享内存数据库的锚定连接。"""
        if self._anchor_connection is not None:
            self._anchor_connection.close()
            self._anchor_connection = None

    def _initialize_database(self) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_records (
                    execution_id TEXT PRIMARY KEY,
                    tool_name TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL,
                    duration_seconds REAL NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    task_id TEXT,
                    tool_call_id TEXT
                )
                """
            )

            # Migrate databases created before task/call correlation
            # columns were introduced.
            existing_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(audit_records)"
                ).fetchall()
            }
            if "task_id" not in existing_columns:
                connection.execute(
                    "ALTER TABLE audit_records ADD COLUMN task_id TEXT"
                )
            if "tool_call_id" not in existing_columns:
                connection.execute(
                    "ALTER TABLE audit_records ADD COLUMN tool_call_id TEXT"
                )

            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS
                idx_audit_tool_name
                ON audit_records(tool_name)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS
                idx_audit_task_id
                ON audit_records(task_id)
                """
            )

            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS
                idx_audit_status
                ON audit_records(status)
                """
            )

            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS
                idx_audit_started_at
                ON audit_records(started_at)
                """
            )

    def save(self, record: AuditRecord) -> None:
        """保存一条审计记录。"""

        if not isinstance(record, AuditRecord):
            raise TypeError("Expected an AuditRecord instance.")

        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO audit_records (
                    execution_id,
                    tool_name,
                    started_at,
                    finished_at,
                    duration_seconds,
                    status,
                    error,
                    task_id,
                    tool_call_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.execution_id,
                    record.tool_name,
                    record.started_at.isoformat(),
                    record.finished_at.isoformat(),
                    record.duration_seconds,
                    record.status,
                    record.error,
                    record.task_id,
                    record.tool_call_id,
                ),
            )

    def get(self, execution_id: str) -> AuditRecord | None:
        """根据执行 ID 获取记录。"""

        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM audit_records
                WHERE execution_id = ?
                """,
                (execution_id,),
            ).fetchone()

        return self._row_to_record(row) if row else None

    def list_records(
        self,
        tool_name: str | None = None,
        status: str | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
        task_id: str | None = None,
        tool_call_id: str | None = None,
    ) -> list[AuditRecord]:
        """按条件查询审计记录，最新记录优先。"""

        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit <= 0
        ):
            raise ValueError("limit must be a positive integer.")

        if (
            isinstance(offset, bool)
            or not isinstance(offset, int)
            or offset < 0
        ):
            raise ValueError("offset must be a non-negative integer.")

        conditions = []
        parameters: list[Any] = []

        if tool_name is not None:
            conditions.append("tool_name = ?")
            parameters.append(tool_name)

        if status is not None:
            conditions.append("status = ?")
            parameters.append(status)

        if task_id is not None:
            conditions.append("task_id = ?")
            parameters.append(task_id)

        if tool_call_id is not None:
            conditions.append("tool_call_id = ?")
            parameters.append(tool_call_id)

        if start_time is not None:
            conditions.append("started_at >= ?")
            parameters.append(start_time.isoformat())

        if end_time is not None:
            conditions.append("started_at <= ?")
            parameters.append(end_time.isoformat())

        where_clause = (
            "WHERE " + " AND ".join(conditions)
            if conditions
            else ""
        )

        parameters.extend([limit, offset])

        query = f"""
            SELECT * FROM audit_records
            {where_clause}
            ORDER BY started_at DESC, execution_id DESC
            LIMIT ? OFFSET ?
        """

        with self._connection() as connection:
            rows = connection.execute(
                query,
                parameters,
            ).fetchall()

        return [
            self._row_to_record(row)
            for row in rows
        ]

    def count(
        self,
        tool_name: str | None = None,
        status: str | None = None,
        task_id: str | None = None,
        tool_call_id: str | None = None,
    ) -> int:
        """统计审计记录数量。"""

        conditions = []
        parameters: list[Any] = []

        if tool_name is not None:
            conditions.append("tool_name = ?")
            parameters.append(tool_name)

        if status is not None:
            conditions.append("status = ?")
            parameters.append(status)

        if task_id is not None:
            conditions.append("task_id = ?")
            parameters.append(task_id)

        if tool_call_id is not None:
            conditions.append("tool_call_id = ?")
            parameters.append(tool_call_id)

        where_clause = (
            "WHERE " + " AND ".join(conditions)
            if conditions
            else ""
        )

        query = f"""
            SELECT COUNT(*) FROM audit_records
            {where_clause}
        """

        with self._connection() as connection:
            return connection.execute(
                query,
                parameters,
            ).fetchone()[0]

    def get_statistics(self) -> dict[str, Any]:
        """获取工具执行统计信息。"""

        with self._connection() as connection:
            total = connection.execute(
                "SELECT COUNT(*) FROM audit_records"
            ).fetchone()[0]

            rows = connection.execute(
                """
                SELECT
                    status,
                    COUNT(*) AS count,
                    AVG(duration_seconds) AS avg_duration
                FROM audit_records
                GROUP BY status
                """
            ).fetchall()

        status_statistics = {
            row["status"]: {
                "count": row["count"],
                "avg_duration_seconds": (
                    row["avg_duration"] or 0.0
                ),
            }
            for row in rows
        }

        succeeded = status_statistics.get(
            "succeeded", {}
        ).get("count", 0)

        return {
            "total": total,
            "succeeded": succeeded,
            "success_rate": (
                succeeded / total if total else 0.0
            ),
            "by_status": status_statistics,
        }

    def delete(self, execution_id: str) -> bool:
        """删除指定审计记录。"""

        with self._connection() as connection:
            cursor = connection.execute(
                """
                DELETE FROM audit_records
                WHERE execution_id = ?
                """,
                (execution_id,),
            )

        return cursor.rowcount > 0

    def clear(self) -> None:
        """清空所有审计记录。"""

        with self._connection() as connection:
            connection.execute(
                "DELETE FROM audit_records"
            )

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> AuditRecord:
        return AuditRecord(
            execution_id=row["execution_id"],
            tool_name=row["tool_name"],
            started_at=datetime.fromisoformat(
                row["started_at"]
            ),
            finished_at=datetime.fromisoformat(
                row["finished_at"]
            ),
            duration_seconds=row["duration_seconds"],
            status=row["status"],
            error=row["error"],
            task_id=row["task_id"],
            tool_call_id=row["tool_call_id"],
        )
