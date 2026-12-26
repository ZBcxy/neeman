
import asyncio
import inspect
import logging
import math
import time

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from aether.tools.audit import AuditRecord, AuditStorage
from aether.tools.base import ToolResult
from aether.tools.registry import ToolRegistry
from aether.logging.redactor import SecretRedactor


@dataclass
class ExecutionRecord:
    """单次工具执行的审计记录。"""

    execution_id: str
    tool_name: str
    started_at: datetime
    finished_at: datetime
    duration_seconds: float
    status: str
    error: str | None = None
    task_id: str | None = None
    tool_call_id: str | None = None

    def to_dict(self) -> dict:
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


class ToolExecutor:
    """Aether 统一工具执行引擎。"""

    def __init__(
        self,
        registry: ToolRegistry,
        default_timeout: float = 30.0,
        audit_storage: AuditStorage | None = None,
        redactor: SecretRedactor | None = None,
    ):
        if (
            isinstance(default_timeout, bool)
            or not isinstance(default_timeout, (int, float))
            or not math.isfinite(default_timeout)
            or default_timeout <= 0
        ):
            raise ValueError(
                "default_timeout must be a positive finite number."
            )

        self.registry = registry
        self.default_timeout = float(default_timeout)

        # 内存审计记录。
        self.audit_log: list[ExecutionRecord] = []

        # SQLite 审计存储。
        self.audit_storage = audit_storage
        if redactor is not None and not isinstance(redactor, SecretRedactor):
            raise TypeError("redactor must be a SecretRedactor instance.")
        self.redactor = redactor or SecretRedactor()

        # 最近一次 SQLite 写入错误。
        self.last_audit_storage_error: str | None = None

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        timeout: float | None = None,
        task_id: str | None = None,
        tool_call_id: str | None = None,
    ) -> ToolResult:
        """执行工具，并自动生成审计记录。

        注意：同步 handler 通过线程运行时，timeout 只能停止等待，
        不能强制终止已经运行的线程或回滚其副作用。需要硬隔离的
        高权限工具必须留待进程级执行边界实现后再开放。
        """
        if task_id is not None and (
            not isinstance(task_id, str) or not task_id.strip()
        ):
            raise ValueError("task_id must be a non-empty string or None.")
        if tool_call_id is not None and (
            not isinstance(tool_call_id, str) or not tool_call_id.strip()
        ):
            raise ValueError(
                "tool_call_id must be a non-empty string or None."
            )

        started_at = datetime.now(timezone.utc)
        monotonic_start = time.perf_counter()

        execution_id = str(uuid4())
        status = "failed"
        error_message = None

        try:
            tool = self.registry.require(name)

            if arguments is None:
                arguments = {}

            if not isinstance(arguments, dict):
                raise ValueError(
                    "Tool arguments must be a dictionary."
                )

            self._validate_arguments(
                tool.parameters,
                arguments,
            )

            effective_timeout = (
                self.default_timeout if timeout is None else timeout
            )

            if (
                isinstance(effective_timeout, bool)
                or not isinstance(effective_timeout, (int, float))
                or not math.isfinite(effective_timeout)
                or effective_timeout <= 0
            ):
                raise ValueError(
                    "timeout must be a positive finite number."
                )

            if inspect.iscoroutinefunction(tool.handler):
                execution = tool.handler(arguments)
            else:
                execution = asyncio.to_thread(
                    tool.handler,
                    arguments,
                )

            result = await asyncio.wait_for(
                execution,
                timeout=float(effective_timeout),
            )

            if not isinstance(result, ToolResult):
                raise TypeError(
                    "Tool handler must return ToolResult."
                )

            if result.success:
                status = "succeeded"
                return ToolResult(
                    success=True,
                    output=self.redactor.redact(result.output),
                )
            status = "failed"
            error_message = self.redactor.redact_text(
                result.error or "Tool execution failed."
            )
            return ToolResult(success=False, error=error_message)

        except asyncio.TimeoutError:
            status = "timed_out"
            error_message = self.redactor.redact_text(
                f"Tool execution timed out: {name}"
            )

            return ToolResult(
                success=False,
                error=error_message,
            )

        except asyncio.CancelledError:
            status = "cancelled"
            error_message = "Tool execution was cancelled."
            raise

        except Exception as exc:
            status = "failed"
            error_message = self.redactor.redact_text(
                f"{type(exc).__name__}: {exc}"
            )

            return ToolResult(
                success=False,
                error=error_message,
            )

        finally:
            finished_at = datetime.now(timezone.utc)
            duration = time.perf_counter() - monotonic_start

            record = ExecutionRecord(
                execution_id=execution_id,
                tool_name=name,
                started_at=started_at,
                finished_at=finished_at,
                duration_seconds=duration,
                status=status,
                error=error_message,
                task_id=task_id,
                tool_call_id=tool_call_id,
            )

            # 第一层：写入内存审计日志。
            self.audit_log.append(record)

            # 第二层：写入 SQLite。
            self.last_audit_storage_error = None

            if self.audit_storage is not None:
                try:
                    self.audit_storage.save(
                        AuditRecord(
                            execution_id=record.execution_id,
                            tool_name=record.tool_name,
                            started_at=record.started_at,
                            finished_at=record.finished_at,
                            duration_seconds=record.duration_seconds,
                            status=record.status,
                            error=record.error,
                            task_id=record.task_id,
                            tool_call_id=record.tool_call_id,
                        )
                    )

                except Exception as exc:
                    self.last_audit_storage_error = self.redactor.redact_text(
                        f"{type(exc).__name__}: {exc}"
                    )
                    logging.getLogger(__name__).error(
                        "Audit persistence failed: %s",
                        self.last_audit_storage_error,
                    )

    def record_control_event(
        self,
        name: str,
        status: str,
        error: str,
        task_id: str | None = None,
        tool_call_id: str | None = None,
    ) -> None:
        """记录未进入 handler 的工具调用控制结果。"""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Tool name cannot be empty.")
        if status not in {"rejected", "failed"}:
            raise ValueError("Control event status must be rejected or failed.")
        if task_id is not None and (
            not isinstance(task_id, str) or not task_id.strip()
        ):
            raise ValueError("task_id must be a non-empty string or None.")
        if tool_call_id is not None and (
            not isinstance(tool_call_id, str) or not tool_call_id.strip()
        ):
            raise ValueError(
                "tool_call_id must be a non-empty string or None."
            )

        now = datetime.now(timezone.utc)
        safe_error = self.redactor.redact_text(error)
        record = ExecutionRecord(
            execution_id=str(uuid4()),
            tool_name=name,
            started_at=now,
            finished_at=now,
            duration_seconds=0.0,
            status=status,
            error=safe_error,
            task_id=task_id,
            tool_call_id=tool_call_id,
        )
        self.audit_log.append(record)
        self.last_audit_storage_error = None

        if self.audit_storage is not None:
            try:
                self.audit_storage.save(
                    AuditRecord(
                        execution_id=record.execution_id,
                        tool_name=record.tool_name,
                        started_at=record.started_at,
                        finished_at=record.finished_at,
                        duration_seconds=record.duration_seconds,
                        status=record.status,
                        error=record.error,
                        task_id=record.task_id,
                        tool_call_id=record.tool_call_id,
                    )
                )
            except Exception as exc:
                self.last_audit_storage_error = self.redactor.redact_text(
                    f"{type(exc).__name__}: {exc}"
                )
                logging.getLogger(__name__).error(
                    "Audit persistence failed: %s",
                    self.last_audit_storage_error,
                )

    def list_audit_records(self) -> list[ExecutionRecord]:
        """返回所有内存审计记录。"""

        return list(self.audit_log)

    def clear_audit_records(self) -> None:
        """清空内存中的审计记录。"""

        self.audit_log.clear()

    @staticmethod
    def _validate_arguments(
        schema: dict[str, Any],
        arguments: dict[str, Any],
    ) -> None:
        """使用 JSON Schema Draft 2020-12 验证工具参数。"""

        if not isinstance(schema, dict):
            raise ValueError(
                "Invalid tool schema: schema must be an object."
            )

        if schema.get("type") == "object":
            properties = schema.get("properties", {})
            required = schema.get("required", [])

            if not isinstance(properties, dict):
                raise ValueError(
                    "Invalid tool schema: properties must be an object."
                )

            if not isinstance(required, list):
                raise ValueError(
                    "Invalid tool schema: required must be a list."
                )

        try:
            Draft202012Validator.check_schema(schema)

        except SchemaError as exc:
            raise ValueError(
                f"Invalid JSON Schema: {exc.message}"
            ) from exc

        validator = Draft202012Validator(schema)

        errors = sorted(
            validator.iter_errors(arguments),
            key=lambda error: (
                list(map(str, error.absolute_path)),
                error.validator or "",
            ),
        )

        if not errors:
            return

        error = errors[0]

        if error.validator == "required":
            missing = error.message.split("'")[1]

            raise ValueError(
                f"Missing required argument: {missing}"
            )

        if error.validator == "additionalProperties":
            unknown = error.message.split("'")[1]

            raise ValueError(
                f"Unknown argument: {unknown}"
            )

        path = ".".join(
            str(part) for part in error.absolute_path
        )

        location = path if path else "arguments"

        raise ValueError(
            f"Invalid argument at '{location}': {error.message}"
        )

    @staticmethod
    def get_execution_time(
        started_at: datetime,
    ) -> float:
        """计算执行耗时，单位为秒。"""

        finished_at = datetime.now(timezone.utc)

        return (
            finished_at - started_at
        ).total_seconds()
