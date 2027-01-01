"""Unified application service shared by CLI, Desktop, Web and HTTP API."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from neeman.config.loader import SettingsLoader
from neeman.config.paths import PathManager
from neeman.config.secrets import SecretManager
from neeman.config.settings import Settings
from neeman.core.runtime import AgentRuntime
from neeman.core.task_storage import TaskStorage
from neeman.logging.redactor import SecretRedactor
from neeman.logging.setup import setup_logging, shutdown_logging
from neeman.tools.audit import AuditStorage

from .agent_management import AgentManagementService
from .approvals import ToolApprovalBroker
from .configuration import ConfigurationManager
from .errors import ValidationError
from .task_monitoring import TaskMonitoringService


class ApplicationService:
    """Single application facade with shared runtime authorization and audit.

    All user interfaces (API, Web, Desktop, CLI) must call this facade instead
    of mutating runtime tasks, approvals or agent profiles directly. Every
    mutating operation delegates to Runtime or AgentRegistry so existing
    permission, approval and audit boundaries remain authoritative.
    """

    def __init__(
        self,
        runtime: AgentRuntime,
        *,
        configuration: ConfigurationManager | None = None,
        tasks: TaskMonitoringService | None = None,
        agents: AgentManagementService | None = None,
        approval_broker: ToolApprovalBroker | None = None,
        agent_registry: Any | None = None,
        audit_storage: AuditStorage | None = None,
        redactor: SecretRedactor | None = None,
        secret_manager: SecretManager | None = None,
        settings_loader: SettingsLoader | None = None,
        path_manager: PathManager | None = None,
        _ownership: dict[str, bool] | None = None,
    ) -> None:
        if not isinstance(runtime, AgentRuntime):
            raise TypeError("runtime must be an AgentRuntime instance.")
        if configuration is not None and not isinstance(
            configuration, ConfigurationManager
        ):
            raise TypeError(
                "configuration must be a ConfigurationManager instance or None."
            )
        if tasks is not None and not isinstance(tasks, TaskMonitoringService):
            raise TypeError(
                "tasks must be a TaskMonitoringService instance or None."
            )
        if agents is not None and not isinstance(
            agents, AgentManagementService
        ):
            raise TypeError(
                "agents must be an AgentManagementService instance or None."
            )
        if approval_broker is not None and not isinstance(
            approval_broker, ToolApprovalBroker
        ):
            raise TypeError(
                "approval_broker must be a ToolApprovalBroker instance or None."
            )
        self.runtime = runtime
        self.audit_storage = (
            audit_storage
            if audit_storage is not None
            else runtime.audit_storage
        )
        self.redactor = redactor or runtime.redactor
        self.secret_manager = secret_manager or runtime.secret_manager
        provided_broker = approval_broker is not None
        self.approval_broker = approval_broker or ToolApprovalBroker(
            redactor=self.redactor
        )
        provided_tasks = tasks is not None
        if tasks is None:
            tasks = TaskMonitoringService(
                runtime,
                audit_storage=self.audit_storage,
                redactor=self.redactor,
            )
        self.tasks = tasks
        if agents is None:
            agents = AgentManagementService(
                agent_registry=agent_registry,
                runtime=runtime,
                audit_storage=self.audit_storage,
                redactor=self.redactor,
            )
        self.agents = agents
        if configuration is None:
            configuration = ConfigurationManager(
                settings=runtime.settings,
                settings_loader=settings_loader,
                path_manager=path_manager,
                secret_manager=self.secret_manager,
                redactor=self.redactor,
                audit_storage=self.audit_storage,
            )
        self.configuration = configuration
        self._ownership = dict(_ownership or {})
        if not provided_broker:
            self._ownership.setdefault("approval_broker", True)
        if not provided_tasks:
            self._ownership.setdefault("tasks", True)
        self._closed = False

        controller = getattr(runtime, "tool_controller", None)
        if controller is not None and self.approval_broker is not None:
            if (
                getattr(controller, "approval_context_handler", None) is None
                and getattr(controller, "approval_handler", None) is None
            ):
                controller.approval_context_handler = (
                    self.approval_broker.request
                )

    @classmethod
    def create(
        cls,
        *,
        runtime: AgentRuntime | None = None,
        settings_loader: SettingsLoader | None = None,
        path_manager: PathManager | None = None,
        settings: Settings | None = None,
        secret_manager: SecretManager | None = None,
        redactor: SecretRedactor | None = None,
        audit_storage: AuditStorage | None = None,
        task_storage: TaskStorage | None = None,
        model_gateway: Any | None = None,
        tool_registry: Any | None = None,
        register_builtins: bool = True,
        approval_broker: ToolApprovalBroker | None = None,
        agent_registry: Any | None = None,
        approval_handler: Any | None = None,
        approval_context_handler: Any | None = None,
        configure_logging: bool = False,
    ) -> "ApplicationService":
        """Compose a service from configuration, or wrap an injected runtime."""
        path_manager = path_manager or PathManager()
        if settings_loader is None:
            settings_loader = SettingsLoader(path_manager=path_manager)
        elif not isinstance(settings_loader, SettingsLoader):
            raise TypeError(
                "settings_loader must be a SettingsLoader instance or None."
            )
        if settings is None:
            settings = settings_loader.load()
        elif not isinstance(settings, Settings):
            raise TypeError("settings must be a Settings instance or None.")
        if secret_manager is None:
            secret_manager = SecretManager(env_file=path_manager.env_file)
        elif not isinstance(secret_manager, SecretManager):
            raise TypeError(
                "secret_manager must be a SecretManager instance or None."
            )
        if redactor is None:
            redactor = SecretRedactor(
                secrets=secret_manager.get_secrets()
            )
        elif not isinstance(redactor, SecretRedactor):
            raise TypeError("redactor must be a SecretRedactor instance or None.")

        ownership = {
            "runtime": False,
            "task_storage": False,
            "audit_storage": False,
            "approval_broker": False,
            "logging": False,
        }
        logging_attempted = False
        try:
            if runtime is None:
                database_path = path_manager.database_path(
                    settings.storage.database
                )
                if audit_storage is None:
                    audit_storage = AuditStorage(database_path)
                    ownership["audit_storage"] = True
                elif not isinstance(audit_storage, AuditStorage):
                    raise TypeError(
                        "audit_storage must be an AuditStorage instance or None."
                    )
                if task_storage is None:
                    task_storage = TaskStorage(
                        database_path,
                        redactor=redactor,
                    )
                    ownership["task_storage"] = True
                elif not isinstance(task_storage, TaskStorage):
                    raise TypeError(
                        "task_storage must be a TaskStorage instance or None."
                    )
                if approval_broker is None:
                    approval_broker = ToolApprovalBroker(redactor=redactor)
                    ownership["approval_broker"] = True
                elif not isinstance(approval_broker, ToolApprovalBroker):
                    raise TypeError(
                        "approval_broker must be a ToolApprovalBroker "
                        "instance or None."
                    )
                handler = (
                    approval_context_handler
                    if approval_context_handler is not None
                    else approval_broker.request
                )
                runtime = AgentRuntime(
                    model_gateway=model_gateway,
                    tool_registry=tool_registry,
                    settings=settings,
                    register_builtins=register_builtins,
                    audit_storage=audit_storage,
                    task_storage=task_storage,
                    secret_manager=secret_manager,
                    redactor=redactor,
                    approval_handler=approval_handler,
                    approval_context_handler=handler,
                )
                ownership["runtime"] = True
            elif not isinstance(runtime, AgentRuntime):
                raise TypeError("runtime must be an AgentRuntime instance or None.")
            else:
                if approval_broker is None:
                    approval_broker = ToolApprovalBroker(redactor=redactor)
                    ownership["approval_broker"] = True
                elif not isinstance(approval_broker, ToolApprovalBroker):
                    raise TypeError(
                        "approval_broker must be a ToolApprovalBroker "
                        "instance or None."
                    )

            if configure_logging:
                logging_attempted = True
                setup_logging(
                    console=False,
                    log_dir=path_manager.resolve("logs"),
                    secret_manager=secret_manager,
                    redactor=redactor,
                )
                ownership["logging"] = True

            return cls(
                runtime,
                approval_broker=approval_broker,
                agent_registry=agent_registry,
                audit_storage=audit_storage,
                redactor=redactor,
                secret_manager=secret_manager,
                settings_loader=settings_loader,
                path_manager=path_manager,
                _ownership=ownership,
            )
        except BaseException as exc:
            cls._rollback_create(
                runtime=runtime if ownership["runtime"] else None,
                approval_broker=(
                    approval_broker if ownership["approval_broker"] else None
                ),
                task_storage=(
                    task_storage if ownership["task_storage"] else None
                ),
                audit_storage=(
                    audit_storage if ownership["audit_storage"] else None
                ),
                logging_attempted=logging_attempted,
                original=exc,
            )
            raise

    @staticmethod
    def _run_awaitable_sync(awaitable: Any) -> None:
        """Run an async cleanup from synchronous initialization code."""

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(awaitable)
            return

        outcome: dict[str, BaseException] = {}

        def runner() -> None:
            try:
                asyncio.run(awaitable)
            except BaseException as exc:  # pragma: no cover - defensive
                outcome["error"] = exc

        thread = threading.Thread(
            target=runner,
            name="neeman-service-cleanup",
        )
        thread.start()
        thread.join()
        if "error" in outcome:
            raise outcome["error"]

    @classmethod
    def _rollback_create(
        cls,
        *,
        runtime: AgentRuntime | None,
        approval_broker: ToolApprovalBroker | None,
        task_storage: TaskStorage | None,
        audit_storage: AuditStorage | None,
        logging_attempted: bool,
        original: BaseException,
    ) -> None:
        """Close resources created by a failed ``create`` in reverse order."""

        errors: list[str] = []

        def record(label: str, exc: BaseException) -> None:
            errors.append(f"{label}: {exc}")

        if logging_attempted:
            try:
                shutdown_logging()
            except Exception as exc:
                record("logging shutdown", exc)
        if runtime is not None:
            try:
                cls._run_awaitable_sync(runtime.close())
            except Exception as exc:
                record("runtime close", exc)
        if approval_broker is not None:
            try:
                approval_broker.close()
            except Exception as exc:
                record("approval broker close", exc)
        if task_storage is not None:
            try:
                task_storage.close()
            except Exception as exc:
                record("task storage close", exc)
        if audit_storage is not None:
            try:
                audit_storage.close()
            except Exception as exc:
                record("audit storage close", exc)

        if errors:
            note = "rollback cleanup errors: " + "; ".join(errors)
            add_note = getattr(original, "add_note", None)
            if callable(add_note):
                add_note(note)

    @property
    def settings(self) -> Settings:
        return self.configuration.settings

    def health(self) -> dict[str, Any]:
        model_info = self._model_info()
        settings = self.settings
        return self.redactor.redact({
            "status": "ok",
            "app": settings.app.name,
            "version": settings.app.version,
            "environment": settings.app.environment,
            "model": model_info,
            "planning_enabled": self.runtime.planning_engine is not None,
        })

    def overview(self) -> dict[str, Any]:
        tasks = self.tasks.list_tasks()
        by_status: dict[str, int] = {}
        for task in tasks:
            status = str(task.get("status"))
            by_status[status] = by_status.get(status, 0) + 1
        agents = self.agents.list_agents(include_disabled=True)
        enabled_agents = sum(1 for agent in agents if agent.get("enabled"))
        audit_stats = None
        if self.audit_storage is not None:
            audit_stats = self.redactor.redact(
                self.audit_storage.get_statistics()
            )
        settings = self.settings
        model_info = self._model_info()
        return self.redactor.redact({
            "app": {
                "name": settings.app.name,
                "version": settings.app.version,
                "environment": settings.app.environment,
            },
            "model": model_info,
            "runtime": {
                "planning_enabled": self.runtime.planning_engine is not None,
                "max_tool_rounds": self.runtime.max_tool_rounds,
                "tool_count": self.runtime.tool_registry.count(),
                "running_task_id": self.tasks.running_task_id,
            },
            "tasks": {
                "total": len(tasks),
                "by_status": by_status,
                "waiting_approval": [
                    task["task_id"]
                    for task in tasks
                    if task.get("status") == "waiting_approval"
                ],
            },
            "agents": {
                "total": len(agents),
                "enabled": enabled_agents,
                "disabled": len(agents) - enabled_agents,
            },
            "approvals": {
                "pending_tool_approvals": self.approval_broker.count_pending(),
            },
            "audit": audit_stats,
            "configuration": {
                "config_path": self.configuration.snapshot()["config_path"],
                "applies_to": "next_runtime_start",
            },
        })

    def _model_info(self) -> dict[str, Any]:
        try:
            return self.runtime.get_model_info()
        except Exception:
            return {"protocol": None, "model": getattr(self.runtime.model, "model", None)}

    def list_tools(self) -> list[dict[str, Any]]:
        try:
            entries = self.runtime.tool_discovery.catalog()
        except Exception as exc:
            raise ValidationError(str(exc)) from exc
        return [self.redactor.redact(entry) for entry in entries]

    def approval_pending(self) -> list[dict[str, Any]]:
        return self.approval_broker.list_pending()

    def approval_history(self, limit: int = 20) -> list[dict[str, Any]]:
        try:
            return self.approval_broker.history(limit=limit)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    def resolve_approval(
        self,
        request_id: str,
        approved: bool,
        *,
        actor: str = "api",
        reason: str | None = None,
    ) -> dict[str, Any]:
        try:
            return self.approval_broker.resolve(
                request_id,
                approved,
                actor=actor,
                reason=reason,
            )
        except (ValueError, TypeError) as exc:
            raise ValidationError(str(exc)) from exc

    def audit_records(
        self,
        *,
        task_id: str | None = None,
        tool_name: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        if self.audit_storage is None:
            return []
        try:
            records = self.audit_storage.list_records(
                tool_name=tool_name,
                status=status,
                task_id=task_id,
                limit=limit,
                offset=offset,
            )
        except (ValueError, TypeError) as exc:
            raise ValidationError(str(exc)) from exc
        return [self.redactor.redact(record.to_dict()) for record in records]

    def audit_agent_events(
        self,
        *,
        agent_id: str | None = None,
        action: str | None = None,
        task_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return self.agents.agent_events(
            agent_id=agent_id,
            action=action,
            task_id=task_id,
        )

    def audit_lifecycle_events(
        self,
        *,
        tool_name: str | None = None,
        action: str | None = None,
    ) -> list[dict[str, Any]]:
        if self.audit_storage is None:
            return []
        return [
            self.redactor.redact(record.to_dict())
            for record in self.audit_storage.list_lifecycle_events(
                tool_name=tool_name,
                action=action,
            )
        ]

    def audit_application_events(
        self,
        *,
        component: str | None = None,
        action: str | None = None,
        limit: int | None = 100,
    ) -> list[dict[str, Any]]:
        if self.audit_storage is None:
            return []
        try:
            records = self.audit_storage.list_application_events(
                component=component,
                action=action,
                limit=limit,
            )
        except (ValueError, TypeError) as exc:
            raise ValidationError(str(exc)) from exc
        return [self.redactor.redact(record.to_dict()) for record in records]

    def audit_events(self, kind: str = "records", **filters: Any) -> list[dict[str, Any]]:
        if kind == "records":
            allowed = {"task_id", "tool_name", "status", "limit", "offset"}
            return self.audit_records(
                **{key: value for key, value in filters.items() if key in allowed}
            )
        if kind == "agents":
            allowed = {"agent_id", "action", "task_id"}
            return self.audit_agent_events(
                **{key: value for key, value in filters.items() if key in allowed}
            )
        if kind == "lifecycle":
            allowed = {"tool_name", "action"}
            return self.audit_lifecycle_events(
                **{key: value for key, value in filters.items() if key in allowed}
            )
        if kind == "applications":
            allowed = {"component", "action", "limit"}
            return self.audit_application_events(
                **{key: value for key, value in filters.items() if key in allowed}
            )
        raise ValidationError(
            "Unknown audit kind; expected records, agents, lifecycle or applications."
        )

    def get_agent_detail(self, agent_id: str) -> dict[str, Any]:
        payload = self.agents.get_agent(agent_id)
        payload["events"] = self.agents.agent_events(agent_id=payload["agent_id"])
        return payload

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        errors: list[str] = []
        first_error: Exception | None = None

        def record(label: str, exc: Exception) -> None:
            nonlocal first_error
            if first_error is None:
                first_error = exc
            errors.append(f"{label}: {exc}")

        if (
            self._ownership.get("approval_broker")
            and self.approval_broker is not None
        ):
            try:
                self.approval_broker.close()
            except Exception as exc:
                record("approval broker close", exc)

        if self._ownership.get("tasks"):
            try:
                self.tasks.close()
            except Exception as exc:
                record("task monitoring close", exc)

        if self._ownership.get("runtime"):
            try:
                await self.runtime.close()
            except Exception as exc:
                record("runtime close", exc)

        if self._ownership.get("task_storage"):
            storage = self.runtime.task_storage
            if storage is not None:
                try:
                    storage.close()
                except Exception as exc:
                    record("task storage close", exc)

        if self._ownership.get("audit_storage"):
            storage = self.audit_storage
            if storage is not None:
                try:
                    storage.close()
                except Exception as exc:
                    record("audit storage close", exc)

        if self._ownership.get("logging"):
            try:
                shutdown_logging()
            except Exception as exc:
                record("logging shutdown", exc)

        if errors:
            raise RuntimeError(
                "Application close encountered errors: " + "; ".join(errors)
            ) from first_error

    def close_sync(self) -> None:
        asyncio.run(self.close())
