"""Agent registry management exposed consistently to every application UI."""

from __future__ import annotations

from typing import Any

from neeman.agents.models import AgentProfile
from neeman.agents.registry import AgentRegistry, AgentRegistryError
from neeman.config.settings import reject_sensitive_fields
from neeman.core.runtime import AgentRuntime
from neeman.logging.redactor import SecretRedactor
from neeman.tools.audit import AuditStorage

from .errors import ConflictError, NotFoundError, ValidationError


class AgentManagementService:
    """Authorized, audited management of declarative agent profiles."""

    def __init__(
        self,
        *,
        agent_registry: AgentRegistry | None = None,
        runtime: AgentRuntime | None = None,
        audit_storage: AuditStorage | None = None,
        redactor: SecretRedactor | None = None,
    ) -> None:
        if agent_registry is not None and not isinstance(
            agent_registry, AgentRegistry
        ):
            raise TypeError(
                "agent_registry must be an AgentRegistry instance or None."
            )
        if runtime is not None and not isinstance(runtime, AgentRuntime):
            raise TypeError("runtime must be an AgentRuntime instance or None.")
        if audit_storage is None and runtime is not None:
            audit_storage = runtime.audit_storage
        if audit_storage is not None and not isinstance(
            audit_storage, AuditStorage
        ):
            raise TypeError("audit_storage must be an AuditStorage or None.")
        if redactor is None and runtime is not None:
            redactor = runtime.redactor
        if redactor is not None and not isinstance(redactor, SecretRedactor):
            raise TypeError("redactor must be a SecretRedactor instance or None.")
        self.audit_storage = audit_storage
        self.redactor = redactor or SecretRedactor()
        if agent_registry is None:
            agent_registry = AgentRegistry(
                audit_storage=audit_storage,
                redactor=self.redactor,
            )
        self.registry = agent_registry
        self.runtime = runtime

    def _snapshot(self, profile: AgentProfile) -> dict[str, Any]:
        payload = profile.to_dict()
        payload["enabled"] = self.registry.is_enabled(profile.agent_id)
        return self.redactor.redact(payload)

    def list_agents(self, *, include_disabled: bool = False) -> list[dict[str, Any]]:
        if not isinstance(include_disabled, bool):
            raise TypeError("include_disabled must be a boolean.")
        entries = self.registry.catalog(include_disabled=include_disabled)
        return [self.redactor.redact(entry) for entry in entries]

    def get_agent(self, agent_id: str) -> dict[str, Any]:
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ValidationError("Agent ID cannot be empty.")
        profile = self.registry.get(agent_id.strip())
        if profile is None:
            raise NotFoundError(f"Agent not found: {agent_id}")
        return self._snapshot(profile)

    def register_agent(
        self,
        profile_data: dict[str, Any] | AgentProfile,
        *,
        actor: str = "system",
    ) -> dict[str, Any]:
        if isinstance(profile_data, AgentProfile):
            profile = profile_data
        elif isinstance(profile_data, dict):
            try:
                reject_sensitive_fields(profile_data)
                profile = AgentProfile.from_dict(profile_data)
            except (ValueError, TypeError) as exc:
                raise ValidationError(str(exc)) from exc
        else:
            raise ValidationError("Agent profile must be a JSON object.")
        try:
            registered = self.registry.register(profile, actor=actor)
        except AgentRegistryError as exc:
            message = str(exc)
            if "already registered" in message.lower():
                raise ConflictError(message) from exc
            raise ValidationError(message) from exc
        except (ValueError, TypeError) as exc:
            raise ValidationError(str(exc)) from exc
        return self._snapshot(registered)

    def enable_agent(self, agent_id: str, *, actor: str = "system") -> dict[str, Any]:
        return self._mutate(
            self.registry.enable,
            agent_id,
            actor=actor,
        )

    def disable_agent(
        self,
        agent_id: str,
        *,
        actor: str = "system",
        reason: str | None = None,
    ) -> dict[str, Any]:
        return self._mutate(
            self.registry.disable,
            agent_id,
            actor=actor,
            reason=reason,
        )

    def unregister_agent(
        self,
        agent_id: str,
        *,
        actor: str = "system",
        reason: str | None = None,
    ) -> dict[str, Any]:
        return self._mutate(
            self.registry.unregister,
            agent_id,
            actor=actor,
            reason=reason,
        )

    def _mutate(
        self,
        operation: Any,
        agent_id: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ValidationError("Agent ID cannot be empty.")
        try:
            profile = operation(agent_id.strip(), **kwargs)
        except KeyError as exc:
            raise NotFoundError(f"Agent not found: {agent_id}") from exc
        except AgentRegistryError as exc:
            raise ConflictError(str(exc)) from exc
        except (ValueError, TypeError) as exc:
            raise ValidationError(str(exc)) from exc
        return self._snapshot(profile)

    def find_agents(
        self,
        *,
        capabilities: Any = None,
        tags: Any = None,
        include_disabled: bool = False,
    ) -> list[dict[str, Any]]:
        try:
            profiles = self.registry.find(
                capabilities=capabilities,
                tags=tags,
                include_disabled=include_disabled,
            )
        except (ValueError, TypeError) as exc:
            raise ValidationError(str(exc)) from exc
        return [self._snapshot(profile) for profile in profiles]

    def agent_events(
        self,
        agent_id: str | None = None,
        action: str | None = None,
        task_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if self.audit_storage is None:
            return []
        return [
            self.redactor.redact(record.to_dict())
            for record in self.audit_storage.list_agent_events(
                agent_id=agent_id,
                action=action,
                task_id=task_id,
            )
        ]
