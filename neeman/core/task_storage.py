from __future__ import annotations

import json
import math
import sqlite3
import time
import uuid
import base64
import os
from pathlib import Path
from threading import RLock

from neeman.core.task import AgentTask
from neeman.logging.redactor import SecretRedactor
from neeman.security.kms import resolve_key_from_provider


def _current_boot_id() -> str | None:
    """Return a stable identifier for the current OS boot, or None if unknown.

    Leases store a monotonic deadline together with this identifier so that a
    backward wall-clock jump cannot delay reclamation while a lease created
    before a reboot is never compared against the new boot's monotonic clock.
    """
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Session Manager"
                r"\Memory Management\PrefetchParameters",
            ) as key:
                boot_id, _ = winreg.QueryValueEx(key, "BootId")
                base_time, _ = winreg.QueryValueEx(key, "BaseTime")
            return f"win-{int(boot_id)}-{int(base_time)}"
        except Exception:
            return None
    try:
        with open("/proc/sys/kernel/random/boot_id", "r", encoding="utf-8") as handle:
            boot_id = handle.read().strip()
        if boot_id:
            return f"linux-{boot_id}"
    except OSError:
        pass
    try:
        with open("/proc/stat", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("btime "):
                    return f"linux-btime-{line.split()[1]}"
    except (OSError, IndexError):
        pass
    return None


class TaskStorage:
    """SQLite persistence for resumable AgentTask execution state."""

    def __init__(
        self,
        db_path: str | Path,
        redactor: SecretRedactor | None = None,
        encryption_key: str | bytes | None = None,
        require_encryption: bool | None = None,
        key_provider: Any | None = None,
    ) -> None:
        self.db_path = str(db_path)
        if redactor is not None and not isinstance(redactor, SecretRedactor):
            raise TypeError("redactor must be a SecretRedactor instance.")
        self.redactor = redactor
        if encryption_key is not None and key_provider is not None:
            raise ValueError(
                "Specify either encryption_key or key_provider, not both."
            )
        configured_key = (
            encryption_key
            if encryption_key is not None
            else (
                resolve_key_from_provider(key_provider, "storage")
                if key_provider is not None
                else os.getenv("NEEMAN_STORAGE_KEY")
            )
        )
        self._encryption_key: bytes | None = None
        if configured_key:
            raw_key = configured_key.encode("utf-8") if isinstance(configured_key, str) else configured_key
            try:
                decoded = base64.urlsafe_b64decode(raw_key + b"=" * (-len(raw_key) % 4))
            except Exception as exc:
                raise ValueError("NEEMAN_STORAGE_KEY must be URL-safe base64 encoding of 32 random bytes.") from exc
            if len(decoded) != 32:
                raise ValueError("NEEMAN_STORAGE_KEY must decode to exactly 32 bytes.")
            self._encryption_key = decoded
        must_encrypt = (os.getenv("NEEMAN_REQUIRE_STORAGE_ENCRYPTION", "false").lower() == "true") if require_encryption is None else require_encryption
        if not isinstance(must_encrypt, bool):
            raise TypeError("require_encryption must be a boolean.")
        if must_encrypt and self._encryption_key is None:
            raise RuntimeError("Storage encryption is required but NEEMAN_STORAGE_KEY is not configured.")
        self.encryption_enabled = self._encryption_key is not None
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
        self._connection.execute(
            """CREATE TABLE IF NOT EXISTS task_leases (
                task_id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                expires_at REAL NOT NULL,
                boot_id TEXT,
                monotonic_expires_at REAL
            )"""
        )
        lease_columns = {
            row["name"]
            for row in self._connection.execute("PRAGMA table_info(task_leases)")
        }
        if "boot_id" not in lease_columns:
            self._connection.execute(
                "ALTER TABLE task_leases ADD COLUMN boot_id TEXT"
            )
        if "monotonic_expires_at" not in lease_columns:
            self._connection.execute(
                "ALTER TABLE task_leases ADD COLUMN monotonic_expires_at REAL"
            )
        self._connection.commit()

    def save(self, task: AgentTask) -> None:
        if not isinstance(task, AgentTask):
            raise TypeError("Expected an AgentTask instance.")
        data = task.to_dict()
        if self.redactor is not None:
            data = self.redactor.redact(data)
        payload = json.dumps(data, ensure_ascii=False)
        if self._encryption_key is not None:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            nonce = os.urandom(12)
            encrypted = AESGCM(self._encryption_key).encrypt(
                nonce, payload.encode("utf-8"), b"NEEMAN_TASK_STORAGE_V1"
            )
            payload = "enc:v1:" + base64.urlsafe_b64encode(nonce + encrypted).decode("ascii")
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

    def save_with_audit_record(self, task: AgentTask, audit_storage, record) -> bool:
        """Atomically persist task state and its audit event when DB paths match.

        Returns False when the stores use different databases; callers must
        then use their explicit fail-closed, non-atomic fallback path.
        """
        from neeman.tools.audit import AuditRecord, AuditStorage

        if not isinstance(task, AgentTask):
            raise TypeError("Expected an AgentTask instance.")
        if not isinstance(audit_storage, AuditStorage):
            raise TypeError("audit_storage must be an AuditStorage instance.")
        if not isinstance(record, AuditRecord):
            raise TypeError("record must be an AuditRecord instance.")
        if self.db_path == ":memory:" or str(audit_storage.db_path) == ":memory:":
            return False
        if Path(self.db_path).resolve() != audit_storage.db_path.resolve():
            return False

        data = task.to_dict()
        if self.redactor is not None:
            data = self.redactor.redact(data)
        payload = json.dumps(data, ensure_ascii=False)
        if self._encryption_key is not None:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            nonce = os.urandom(12)
            encrypted = AESGCM(self._encryption_key).encrypt(
                nonce, payload.encode("utf-8"), b"NEEMAN_TASK_STORAGE_V1"
            )
            payload = "enc:v1:" + base64.urlsafe_b64encode(nonce + encrypted).decode("ascii")

        with self._lock, audit_storage._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO agent_tasks (task_id, status, created_at, updated_at, payload)
                VALUES (?, ?, ?, ?, ?)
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
            audit_storage._save_on_connection(self._connection, record)
        return True

    def get(self, task_id: str) -> AgentTask | None:
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("task_id cannot be empty.")
        with self._lock:
            row = self._connection.execute(
                "SELECT payload FROM agent_tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
        if row is None:
            return None
        payload = row["payload"]
        if payload.startswith("enc:v1:"):
            if self._encryption_key is None:
                raise RuntimeError("This task is encrypted; configure NEEMAN_STORAGE_KEY to read it.")
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            blob = base64.urlsafe_b64decode(payload[7:].encode("ascii"))
            try:
                clear = AESGCM(self._encryption_key).decrypt(
                    blob[:12], blob[12:], b"NEEMAN_TASK_STORAGE_V1"
                )
            except Exception as exc:
                raise RuntimeError("Task storage authentication failed; wrong key or corrupted data.") from exc
            payload = clear.decode("utf-8")
        return AgentTask.from_dict(json.loads(payload))

    @staticmethod
    def _decode_storage_key(key: str | bytes) -> bytes:
        raw_key = key.encode("utf-8") if isinstance(key, str) else key
        try:
            padded = raw_key + b"=" * (-len(raw_key) % 4)
            decoded = base64.b64decode(padded, altchars=b"-_", validate=True)
        except Exception as exc:
            raise ValueError(
                "Storage key must be URL-safe base64 encoding of 32 random bytes."
            ) from exc
        if len(decoded) != 32:
            raise ValueError(
                "Storage key must decode to exactly 32 bytes."
            )
        return decoded

    def rotate_encryption_key(self, new_key: str | bytes) -> int:
        """Atomically re-encrypt every task payload under a new AES-GCM key.

        The in-memory key is changed only after the database transaction commits.
        Plaintext legacy rows are encrypted as part of the same rotation.
        """
        if not isinstance(new_key, (str, bytes)):
            raise TypeError("new_key must be URL-safe base64 text or bytes.")
        decoded_new_key = self._decode_storage_key(new_key)
        if self._encryption_key is None:
            raise RuntimeError(
                "Cannot rotate task storage without the current encryption key."
            )
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        updated = 0
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                rows = self._connection.execute(
                    "SELECT task_id, payload FROM agent_tasks"
                ).fetchall()
                replacements: list[tuple[str, str]] = []
                for row in rows:
                    payload = row["payload"]
                    if payload.startswith("enc:v1:"):
                        blob = base64.urlsafe_b64decode(payload[7:].encode("ascii"))
                        clear = AESGCM(self._encryption_key).decrypt(
                            blob[:12], blob[12:], b"NEEMAN_TASK_STORAGE_V1"
                        )
                    else:
                        clear = payload.encode("utf-8")
                    nonce = os.urandom(12)
                    encrypted = AESGCM(decoded_new_key).encrypt(
                        nonce, clear, b"NEEMAN_TASK_STORAGE_V1"
                    )
                    replacement = "enc:v1:" + base64.urlsafe_b64encode(
                        nonce + encrypted
                    ).decode("ascii")
                    replacements.append((replacement, row["task_id"]))
                self._connection.executemany(
                    "UPDATE agent_tasks SET payload = ? WHERE task_id = ?",
                    replacements,
                )
                self._connection.commit()
                updated = len(replacements)
            except Exception:
                self._connection.rollback()
                raise
            self._encryption_key = decoded_new_key
            self.encryption_enabled = True
        return updated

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


    @staticmethod
    def _lease_is_active(
        row: sqlite3.Row | None,
        *,
        now_wall: float,
        now_monotonic: float,
        boot_id: str | None,
    ) -> bool:
        if row is None:
            return False
        if row["expires_at"] <= now_wall:
            return False
        stored_boot = row["boot_id"]
        stored_monotonic = row["monotonic_expires_at"]
        if stored_boot is not None and boot_id is not None:
            if stored_boot != boot_id:
                # A lease written before a reboot belongs to a dead process.
                return False
            if stored_monotonic is not None and stored_monotonic <= now_monotonic:
                # The wall clock moved backward but monotonic time advanced
                # past the lease deadline on the same boot.
                return False
        return True

    def claim_lease(
        self, task_id: str, owner_id: str, ttl_seconds: float = 60.0
    ) -> bool:
        """Atomically claim a task lease; expired leases may be reclaimed."""
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("task_id cannot be empty.")
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("owner_id cannot be empty.")
        if (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, (int, float))
            or not math.isfinite(ttl_seconds)
            or ttl_seconds <= 0
        ):
            raise ValueError("ttl_seconds must be a positive finite number.")
        now_wall = time.time()
        now_monotonic = time.monotonic()
        boot_id = _current_boot_id()
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._connection.execute(
                    "SELECT owner_id, expires_at, boot_id, monotonic_expires_at "
                    "FROM task_leases WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                if (
                    self._lease_is_active(
                        row,
                        now_wall=now_wall,
                        now_monotonic=now_monotonic,
                        boot_id=boot_id,
                    )
                    and row["owner_id"] != owner_id
                ):
                    self._connection.rollback()
                    return False
                self._connection.execute(
                    "INSERT INTO task_leases("
                    "task_id, owner_id, expires_at, boot_id, monotonic_expires_at"
                    ") VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(task_id) DO UPDATE SET "
                    "owner_id=excluded.owner_id, expires_at=excluded.expires_at, "
                    "boot_id=excluded.boot_id, "
                    "monotonic_expires_at=excluded.monotonic_expires_at",
                    (
                        task_id,
                        owner_id,
                        now_wall + float(ttl_seconds),
                        boot_id,
                        now_monotonic + float(ttl_seconds),
                    ),
                )
                self._connection.commit()
                return True
            except Exception:
                self._connection.rollback()
                raise

    def renew_lease(
        self, task_id: str, owner_id: str, ttl_seconds: float = 60.0
    ) -> bool:
        if (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, (int, float))
            or not math.isfinite(ttl_seconds)
            or ttl_seconds <= 0
        ):
            raise ValueError("ttl_seconds must be a positive finite number.")
        now_wall = time.time()
        now_monotonic = time.monotonic()
        boot_id = _current_boot_id()
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._connection.execute(
                    "SELECT owner_id, expires_at, boot_id, monotonic_expires_at "
                    "FROM task_leases WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                if (
                    row is None
                    or row["owner_id"] != owner_id
                    or not self._lease_is_active(
                        row,
                        now_wall=now_wall,
                        now_monotonic=now_monotonic,
                        boot_id=boot_id,
                    )
                ):
                    self._connection.rollback()
                    return False
                self._connection.execute(
                    "UPDATE task_leases SET expires_at = ?, boot_id = ?, "
                    "monotonic_expires_at = ? WHERE task_id = ? AND owner_id = ?",
                    (
                        now_wall + float(ttl_seconds),
                        boot_id,
                        now_monotonic + float(ttl_seconds),
                        task_id,
                        owner_id,
                    ),
                )
                self._connection.commit()
                return True
            except Exception:
                self._connection.rollback()
                raise

    def release_lease(self, task_id: str, owner_id: str) -> bool:
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "DELETE FROM task_leases WHERE task_id = ? AND owner_id = ?",
                (task_id, owner_id),
            )
            return cursor.rowcount == 1

    def close(self) -> None:
        with self._lock:
            self._connection.close()
