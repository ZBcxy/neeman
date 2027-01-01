
import sqlite3
import base64
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from contextlib import contextmanager
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone

from neeman.security.kms import resolve_key_from_provider
from pathlib import Path
from threading import RLock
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


@dataclass
class LifecycleAuditRecord:
    """Audit trail entry for tool lifecycle changes."""

    event_id: str
    tool_name: str
    action: str
    from_state: str | None
    to_state: str | None
    version: str | None
    timestamp: datetime
    reason: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "tool_name": self.tool_name,
            "action": self.action,
            "from_state": self.from_state,
            "to_state": self.to_state,
            "version": self.version,
            "timestamp": self.timestamp.isoformat(),
            "reason": self.reason,
            "details": dict(self.details),
        }


@dataclass
class AgentAuditRecord:
    """Audit trail entry for multi-agent registry/communication/delegation events."""

    event_id: str
    agent_id: str
    action: str
    timestamp: datetime
    task_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "agent_id": self.agent_id,
            "action": self.action,
            "timestamp": self.timestamp.isoformat(),
            "task_id": self.task_id,
            "details": dict(self.details),
        }


@dataclass
class ApplicationAuditRecord:
    """Audit trail entry for application-layer actions (configuration, UI)."""

    event_id: str
    component: str
    action: str
    timestamp: datetime
    actor: str = "system"
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "component": self.component,
            "action": self.action,
            "timestamp": self.timestamp.isoformat(),
            "actor": self.actor,
            "details": dict(self.details),
        }


class AuditStorage:
    """SQLite 工具执行审计存储。"""

    def __init__(
        self,
        db_path: str | Path,
        encryption_key: str | bytes | None = None,
        require_encryption: bool | None = None,
        key_provider: Any | None = None,
    ):
        if encryption_key is not None and key_provider is not None:
            raise ValueError(
                "Specify either encryption_key or key_provider, not both."
            )
        configured_key = (
            encryption_key
            if encryption_key is not None
            else (
                resolve_key_from_provider(key_provider, "audit")
                if key_provider is not None
                else os.getenv("NEEMAN_AUDIT_KEY")
            )
        )
        self._encryption_key = self._decode_key(configured_key) if configured_key else None
        must_encrypt = (
            os.getenv("NEEMAN_REQUIRE_AUDIT_ENCRYPTION", "false").lower() == "true"
            if require_encryption is None
            else require_encryption
        )
        if not isinstance(must_encrypt, bool):
            raise TypeError("require_encryption must be a boolean.")
        if must_encrypt and self._encryption_key is None:
            raise RuntimeError(
                "Audit encryption is required but NEEMAN_AUDIT_KEY is not configured."
            )
        self.encryption_enabled = self._encryption_key is not None
        self._lock = RLock()
        self.db_path = Path(db_path)
        self._memory_uri = None
        self._anchor_connection = None

        if str(db_path) == ":memory:":
            self._memory_uri = (
                f"file:neeman_audit_{uuid4().hex}?mode=memory&cache=shared"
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

    @staticmethod
    def _decode_key(key: str | bytes) -> bytes:
        raw = key.encode("utf-8") if isinstance(key, str) else key
        try:
            padded = raw + b"=" * (-len(raw) % 4)
            decoded = base64.b64decode(padded, altchars=b"-_", validate=True)
        except Exception as exc:
            raise ValueError(
                "NEEMAN_AUDIT_KEY must be URL-safe base64 encoding of 32 random bytes."
            ) from exc
        if len(decoded) != 32:
            raise ValueError(
                "NEEMAN_AUDIT_KEY must decode to exactly 32 bytes."
            )
        return decoded

    def _encode_error(self, execution_id: str, error: str | None) -> str | None:
        if error is None:
            return None
        if self._encryption_key is None:
            return error
        nonce = os.urandom(12)
        ciphertext = AESGCM(self._encryption_key).encrypt(
            nonce, error.encode("utf-8"), execution_id.encode("utf-8")
        )
        return "enc:v1:" + base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")

    def _decode_error(self, execution_id: str, stored: str | None) -> str | None:
        if stored is None or not stored.startswith("enc:v1:"):
            return stored  # Legacy plaintext rows remain readable during migration.
        if self._encryption_key is None:
            raise RuntimeError(
                "Encrypted audit details require NEEMAN_AUDIT_KEY."
            )
        try:
            payload = base64.urlsafe_b64decode(stored[7:].encode("ascii"))
            plaintext = AESGCM(self._encryption_key).decrypt(
                payload[:12], payload[12:], execution_id.encode("utf-8")
            )
            return plaintext.decode("utf-8")
        except Exception as exc:
            raise RuntimeError(
                "Audit detail authentication failed; refusing to return untrusted data."
            ) from exc

    def rotate_encryption_key(self, new_key: str | bytes) -> None:
        """Atomically re-encrypt all non-null audit details with a new key."""
        if self._encryption_key is None:
            raise RuntimeError("Audit key rotation requires the current audit key.")
        decoded_new_key = self._decode_key(new_key)
        # Serialize same-instance readers/writers and acquire SQLite's write
        # reservation before reading. Without BEGIN IMMEDIATE, another process
        # could insert an old-key ciphertext after the rotation snapshot and
        # before commit, making that row unreadable with the newly active key.
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                "SELECT execution_id, error FROM audit_records WHERE error IS NOT NULL"
            ).fetchall()
            replacements = []
            for row in rows:
                plaintext = self._decode_error(row["execution_id"], row["error"])
                nonce = os.urandom(12)
                encrypted = AESGCM(decoded_new_key).encrypt(
                    nonce, plaintext.encode("utf-8"), row["execution_id"].encode("utf-8")
                )
                replacements.append((
                    "enc:v1:" + base64.urlsafe_b64encode(nonce + encrypted).decode("ascii"),
                    row["execution_id"],
                ))
            connection.executemany(
                "UPDATE audit_records SET error = ? WHERE execution_id = ?",
                replacements,
            )
            # The in-memory key changes only after _connection commits. If any
            # row fails authentication, SQLite rolls back and the old key stays.
            connection.commit()
            self._encryption_key = decoded_new_key
            self.encryption_enabled = True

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

            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS tool_lifecycle_events (
                    event_id TEXT PRIMARY KEY,
                    tool_name TEXT NOT NULL,
                    action TEXT NOT NULL,
                    from_state TEXT,
                    to_state TEXT,
                    version TEXT,
                    timestamp TEXT NOT NULL,
                    reason TEXT,
                    details TEXT
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS
                idx_lifecycle_tool_name
                ON tool_lifecycle_events(tool_name)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS
                idx_lifecycle_timestamp
                ON tool_lifecycle_events(timestamp)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_events (
                    event_id TEXT PRIMARY KEY,
                    agent_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    task_id TEXT,
                    details TEXT
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS
                idx_agent_events_agent_id
                ON agent_events(agent_id)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS
                idx_agent_events_action
                ON agent_events(action)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS
                idx_agent_events_task_id
                ON agent_events(task_id)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS
                idx_agent_events_timestamp
                ON agent_events(timestamp)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS application_events (
                    event_id TEXT PRIMARY KEY,
                    component TEXT NOT NULL,
                    action TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    details TEXT
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS
                idx_application_events_component
                ON application_events(component)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS
                idx_application_events_timestamp
                ON application_events(timestamp)
                """
            )

    def save(self, record: AuditRecord) -> None:
        """保存一条审计记录。"""

        if not isinstance(record, AuditRecord):
            raise TypeError("Expected an AuditRecord instance.")

        with self._lock, self._connection() as connection:
            self._save_on_connection(connection, record)

    def _save_on_connection(self, connection: sqlite3.Connection, record: AuditRecord) -> None:
        """Insert an audit record using a caller-owned transaction."""
        if not isinstance(record, AuditRecord):
            raise TypeError("Expected an AuditRecord instance.")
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
                self._encode_error(record.execution_id, record.error),
                record.task_id,
                record.tool_call_id,
            ),
        )

    def save_lifecycle_event(self, record: LifecycleAuditRecord) -> None:
        """Persist a tool lifecycle audit event."""
        if not isinstance(record, LifecycleAuditRecord):
            raise TypeError("Expected a LifecycleAuditRecord instance.")
        if not isinstance(record.tool_name, str) or not record.tool_name.strip():
            raise ValueError("Tool name cannot be empty.")
        if not isinstance(record.action, str) or not record.action.strip():
            raise ValueError("Lifecycle action cannot be empty.")
        if not isinstance(record.timestamp, datetime):
            raise TypeError("timestamp must be a datetime.")
        if not isinstance(record.details, dict):
            raise TypeError("details must be a dictionary.")

        details_json = json.dumps(
            record.details,
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO tool_lifecycle_events (
                    event_id,
                    tool_name,
                    action,
                    from_state,
                    to_state,
                    version,
                    timestamp,
                    reason,
                    details
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.event_id,
                    record.tool_name,
                    record.action,
                    record.from_state,
                    record.to_state,
                    record.version,
                    record.timestamp.isoformat(),
                    record.reason,
                    details_json,
                ),
            )

    def list_lifecycle_events(
        self,
        tool_name: str | None = None,
        action: str | None = None,
    ) -> list[LifecycleAuditRecord]:
        """List persisted lifecycle events in chronological order."""
        conditions = []
        parameters: list[Any] = []
        if tool_name is not None:
            conditions.append("tool_name = ?")
            parameters.append(tool_name)
        if action is not None:
            conditions.append("action = ?")
            parameters.append(action)
        where_clause = (
            "WHERE " + " AND ".join(conditions)
            if conditions
            else ""
        )
        query = f"""
            SELECT * FROM tool_lifecycle_events
            {where_clause}
            ORDER BY timestamp ASC, event_id ASC
        """
        with self._lock, self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        records = []
        for row in rows:
            try:
                details = json.loads(row["details"]) if row["details"] else {}
            except json.JSONDecodeError:
                details = {}
            if not isinstance(details, dict):
                details = {}
            records.append(
                LifecycleAuditRecord(
                    event_id=row["event_id"],
                    tool_name=row["tool_name"],
                    action=row["action"],
                    from_state=row["from_state"],
                    to_state=row["to_state"],
                    version=row["version"],
                    timestamp=datetime.fromisoformat(row["timestamp"]),
                    reason=row["reason"],
                    details=details,
                )
            )
        return records

    def save_agent_event(self, record: AgentAuditRecord) -> None:
        """Persist a multi-agent audit event."""
        if not isinstance(record, AgentAuditRecord):
            raise TypeError("Expected an AgentAuditRecord instance.")
        if not isinstance(record.agent_id, str) or not record.agent_id.strip():
            raise ValueError("Agent ID cannot be empty.")
        if not isinstance(record.action, str) or not record.action.strip():
            raise ValueError("Agent action cannot be empty.")
        if not isinstance(record.timestamp, datetime):
            raise TypeError("timestamp must be a datetime.")
        if not isinstance(record.details, dict):
            raise TypeError("details must be a dictionary.")
        details_json = json.dumps(
            record.details,
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO agent_events (
                    event_id,
                    agent_id,
                    action,
                    timestamp,
                    task_id,
                    details
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    record.event_id,
                    record.agent_id,
                    record.action,
                    record.timestamp.isoformat(),
                    record.task_id,
                    details_json,
                ),
            )

    def list_agent_events(
        self,
        agent_id: str | None = None,
        action: str | None = None,
        task_id: str | None = None,
    ) -> list[AgentAuditRecord]:
        """List persisted multi-agent audit events in chronological order."""
        conditions = []
        parameters: list[Any] = []
        if agent_id is not None:
            conditions.append("agent_id = ?")
            parameters.append(agent_id)
        if action is not None:
            conditions.append("action = ?")
            parameters.append(action)
        if task_id is not None:
            conditions.append("task_id = ?")
            parameters.append(task_id)
        where_clause = (
            "WHERE " + " AND ".join(conditions)
            if conditions
            else ""
        )
        query = f"""
            SELECT * FROM agent_events
            {where_clause}
            ORDER BY timestamp ASC, event_id ASC
        """
        with self._lock, self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        records = []
        for row in rows:
            try:
                details = json.loads(row["details"]) if row["details"] else {}
            except json.JSONDecodeError:
                details = {}
            if not isinstance(details, dict):
                details = {}
            records.append(
                AgentAuditRecord(
                    event_id=row["event_id"],
                    agent_id=row["agent_id"],
                    action=row["action"],
                    timestamp=datetime.fromisoformat(row["timestamp"]),
                    task_id=row["task_id"],
                    details=details,
                )
            )
        return records

    def save_application_event(self, record: ApplicationAuditRecord) -> None:
        """Persist an application-layer audit event."""
        if not isinstance(record, ApplicationAuditRecord):
            raise TypeError("Expected an ApplicationAuditRecord instance.")
        if not isinstance(record.component, str) or not record.component.strip():
            raise ValueError("Application event component cannot be empty.")
        if not isinstance(record.action, str) or not record.action.strip():
            raise ValueError("Application event action cannot be empty.")
        if not isinstance(record.actor, str) or not record.actor.strip():
            raise ValueError("Application event actor cannot be empty.")
        if not isinstance(record.timestamp, datetime):
            raise TypeError("timestamp must be a datetime.")
        if not isinstance(record.details, dict):
            raise TypeError("details must be a dictionary.")
        details_json = json.dumps(
            record.details,
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO application_events (
                    event_id,
                    component,
                    action,
                    timestamp,
                    actor,
                    details
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    record.event_id,
                    record.component,
                    record.action,
                    record.timestamp.isoformat(),
                    record.actor,
                    details_json,
                ),
            )

    def list_application_events(
        self,
        component: str | None = None,
        action: str | None = None,
        limit: int | None = None,
    ) -> list[ApplicationAuditRecord]:
        """List persisted application events in chronological order."""
        conditions = []
        parameters: list[Any] = []
        if component is not None:
            conditions.append("component = ?")
            parameters.append(component)
        if action is not None:
            conditions.append("action = ?")
            parameters.append(action)
        where_clause = (
            "WHERE " + " AND ".join(conditions)
            if conditions
            else ""
        )
        query = f"""
            SELECT * FROM application_events
            {where_clause}
            ORDER BY timestamp ASC, event_id ASC
        """
        with self._lock, self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        records = []
        for row in rows:
            try:
                details = json.loads(row["details"]) if row["details"] else {}
            except json.JSONDecodeError:
                details = {}
            if not isinstance(details, dict):
                details = {}
            records.append(
                ApplicationAuditRecord(
                    event_id=row["event_id"],
                    component=row["component"],
                    action=row["action"],
                    timestamp=datetime.fromisoformat(row["timestamp"]),
                    actor=row["actor"],
                    details=details,
                )
            )
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                raise ValueError("limit must be a positive integer.")
            records = records[-limit:]
        return records

    def get(self, execution_id: str) -> AuditRecord | None:
        """根据执行 ID 获取记录。"""

        with self._lock, self._connection() as connection:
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

        with self._lock, self._connection() as connection:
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

    def _row_to_record(self, row: sqlite3.Row) -> AuditRecord:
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
            error=self._decode_error(row["execution_id"], row["error"]),
            task_id=row["task_id"],
            tool_call_id=row["tool_call_id"],
        )
