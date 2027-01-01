"""Validated, redacted and audited configuration management."""

from __future__ import annotations

import threading
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from neeman.config.loader import SettingsLoader
from neeman.config.secrets import PROVIDER_ENV_KEYS, SecretManager
from neeman.config.settings import Settings, reject_sensitive_fields
from neeman.logging.redactor import SecretRedactor
from neeman.tools.audit import ApplicationAuditRecord, AuditStorage

from .errors import ValidationError

EDITABLE_SECRET_KEYS = tuple(sorted(set(PROVIDER_ENV_KEYS.values())))


def _merge_patch(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(base)
    for key, value in patch.items():
        if (
            key in result
            and isinstance(result[key], dict)
            and isinstance(value, dict)
        ):
            result[key] = _merge_patch(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def _changed_paths(
    before: Any,
    after: Any,
    prefix: str = "",
) -> list[str]:
    if isinstance(before, dict) and isinstance(after, dict):
        paths: list[str] = []
        for key in sorted(set(before) | set(after)):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in before or key not in after:
                paths.append(path)
            else:
                paths.extend(_changed_paths(before[key], after[key], path))
        return paths
    if before != after:
        return [prefix or "root"]
    return []


class ConfigurationManager:
    """Expose and update persisted configuration without leaking secrets."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        settings_loader: SettingsLoader | None = None,
        path_manager: Any | None = None,
        secret_manager: SecretManager | None = None,
        redactor: SecretRedactor | None = None,
        audit_storage: AuditStorage | None = None,
    ) -> None:
        if settings is not None and not isinstance(settings, Settings):
            raise TypeError("settings must be a Settings instance or None.")
        if settings_loader is not None and not isinstance(
            settings_loader, SettingsLoader
        ):
            raise TypeError("settings_loader must be a SettingsLoader or None.")
        if secret_manager is not None and not isinstance(
            secret_manager, SecretManager
        ):
            raise TypeError("secret_manager must be a SecretManager or None.")
        if redactor is not None and not isinstance(redactor, SecretRedactor):
            raise TypeError("redactor must be a SecretRedactor instance or None.")
        if audit_storage is not None and not isinstance(
            audit_storage, AuditStorage
        ):
            raise TypeError("audit_storage must be an AuditStorage or None.")
        if settings_loader is None:
            settings_loader = SettingsLoader(path_manager=path_manager)
        self.loader = settings_loader
        self.secret_manager = secret_manager or SecretManager(
            env_file=(
                Path(path_manager.env_file)
                if path_manager is not None
                else None
            )
        )
        self.redactor = redactor or SecretRedactor(
            secrets=self.secret_manager.get_secrets()
        )
        self.audit_storage = audit_storage
        self._lock = threading.RLock()
        self._settings = settings if settings is not None else self.loader.load()
        if not isinstance(self._settings, Settings):
            raise TypeError("Loaded settings must be a Settings instance.")

    @property
    def settings(self) -> Settings:
        with self._lock:
            return self._settings

    @property
    def config_path(self) -> Path:
        return Path(self.loader.config_path)

    def snapshot(self) -> dict[str, Any]:
        """Return validated settings plus non-secret credential presence."""
        with self._lock:
            settings_payload = self._settings.to_dict()
            secret_status = []
            for name in EDITABLE_SECRET_KEYS:
                value = self.secret_manager.get_secret(name)
                secret_status.append({
                    "name": name,
                    "configured": bool(value),
                })
            return {
                "settings": deepcopy(settings_payload),
                "secrets": {
                    "provider_keys": secret_status,
                    "values_exposed": False,
                    "storage": "process_environment_only",
                },
                "config_path": str(self.config_path),
                "editable_sections": [
                    "app",
                    "model",
                    "runtime",
                    "security",
                    "storage",
                ],
                "apply_semantics": "persisted_for_next_runtime_start",
            }

    def update_settings(
        self,
        patch: dict[str, Any],
        *,
        actor: str = "system",
    ) -> dict[str, Any]:
        """Validate, audit and atomically persist a settings patch."""
        if not isinstance(patch, dict):
            raise TypeError("Configuration patch must be a dictionary.")
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("actor must be a non-empty string.")
        if not patch:
            return self.snapshot()
        try:
            reject_sensitive_fields(patch)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        with self._lock:
            before = self._settings.to_dict()
            merged = _merge_patch(before, patch)
            try:
                new_settings = Settings.from_dict(merged)
            except (ValueError, TypeError) as exc:
                raise ValidationError(str(exc)) from exc
            changed = _changed_paths(before, new_settings.to_dict())
            self._audit(
                "configuration",
                "update",
                actor=actor.strip(),
                details={
                    "changed_fields": changed,
                    "sections": sorted(
                        key for key in patch if isinstance(key, str)
                    ),
                    "applies_to": "next_runtime_start",
                },
            )
            self.loader.save(new_settings)
            self._settings = new_settings
            return self.snapshot()

    def reload(self) -> dict[str, Any]:
        """Reload configuration from disk."""
        with self._lock:
            self._settings = self.loader.load()
            return self.snapshot()

    def set_secret(
        self,
        name: str,
        value: str,
        *,
        actor: str = "system",
    ) -> dict[str, Any]:
        """Set an allowlisted provider credential in the current process only."""
        self._validate_secret_name(name)
        if not isinstance(value, str) or not value.strip():
            raise ValidationError("Secret value cannot be empty.")
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("actor must be a non-empty string.")
        value = value.strip()
        self._audit(
            "configuration",
            "secret_set",
            actor=actor.strip(),
            details={"name": name, "persisted": False},
        )
        self.secret_manager.set_secret(name, value)
        self.redactor.add_secret(value)
        return self.snapshot()

    def remove_secret(
        self,
        name: str,
        *,
        actor: str = "system",
    ) -> dict[str, Any]:
        """Remove an allowlisted provider credential from the current process."""
        self._validate_secret_name(name)
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("actor must be a non-empty string.")
        previous = self.secret_manager.get_secret(name)
        self._audit(
            "configuration",
            "secret_removed",
            actor=actor.strip(),
            details={"name": name, "was_configured": bool(previous)},
        )
        removed = self.secret_manager.remove_secret(name)
        if previous:
            self.redactor.remove_secret(previous)
        return {
            "removed": bool(removed),
            "configuration": self.snapshot(),
        }

    def _validate_secret_name(self, name: Any) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ValidationError("Secret name cannot be empty.")
        if name.strip() not in EDITABLE_SECRET_KEYS:
            raise ValidationError(
                "Only allowlisted provider credentials can be changed: "
                + ", ".join(EDITABLE_SECRET_KEYS)
            )

    def _audit(
        self,
        component: str,
        action: str,
        *,
        actor: str,
        details: dict[str, Any],
    ) -> None:
        if self.audit_storage is None:
            return
        safe_details = self.redactor.redact(details)
        self.audit_storage.save_application_event(
            ApplicationAuditRecord(
                event_id=str(uuid4()),
                component=component,
                action=action,
                timestamp=datetime.now(timezone.utc),
                actor=actor,
                details=safe_details,
            )
        )
