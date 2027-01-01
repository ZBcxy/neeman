"""Audited, redacted point-to-point communication between registered agents."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from neeman.agents.isolation import AgentIsolationPolicy
from neeman.agents.models import AgentMessage
from neeman.agents.registry import AgentRegistry
from neeman.tools.audit import AgentAuditRecord, AuditStorage


class AgentCommunicationError(RuntimeError):
    """Agent communication could not be delivered (fail-closed)."""


class AgentMessageBus:
    """In-memory, bounded, redacted and audited agent message bus."""

    def __init__(
        self,
        registry: AgentRegistry,
        *,
        audit_storage: AuditStorage | None = None,
        redactor: Any | None = None,
        max_message_chars: int = 65_536,
        inbox_limit: int = 1000,
    ) -> None:
        if not isinstance(registry, AgentRegistry):
            raise TypeError("registry must be an AgentRegistry instance.")
        if audit_storage is not None and not isinstance(audit_storage, AuditStorage):
            raise TypeError("audit_storage must be an AuditStorage or None.")
        if redactor is not None and not callable(getattr(redactor, "redact_text", None)):
            raise TypeError("redactor must provide redact_text or be None.")
        for name, value in (
            ("max_message_chars", max_message_chars),
            ("inbox_limit", inbox_limit),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer.")
        self.registry = registry
        self.audit_storage = audit_storage
        self.redactor = redactor
        self.max_message_chars = max_message_chars
        self.inbox_limit = inbox_limit
        self._inboxes: dict[str, list[AgentMessage]] = {}
        self._history: list[AgentMessage] = []
        self._lock = threading.RLock()

    def _persist(
        self,
        action: str,
        agent_id: str,
        details: dict[str, Any],
        *,
        task_id: str | None = None,
    ) -> None:
        if self.audit_storage is None:
            return
        safe_details = dict(details)
        if self.redactor is not None:
            safe_details = self.redactor.redact(safe_details)
        self.audit_storage.save_agent_event(
            AgentAuditRecord(
                event_id=str(uuid4()),
                agent_id=agent_id,
                action=action,
                timestamp=datetime.now(timezone.utc),
                task_id=task_id,
                details=safe_details,
            )
        )

    def send(
        self,
        sender: str,
        recipient: str,
        content: str,
        *,
        kind: str = "message",
        task_id: str | None = None,
        correlation_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AgentMessage:
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Message content cannot be empty.")
        if len(content) > self.max_message_chars:
            raise ValueError(
                f"Message content cannot exceed {self.max_message_chars} characters."
            )
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, dict):
            raise TypeError("metadata must be a dictionary.")
        sender_profile = self.registry.require(sender, active=True)
        self.registry.require(recipient, active=True)
        if not AgentIsolationPolicy.agent_allowed(sender_profile, recipient):
            self._persist(
                "message_denied",
                sender_profile.agent_id,
                {
                    "sender": sender_profile.agent_id,
                    "recipient": recipient,
                    "kind": kind,
                    "reason": "sender allowed_agents does not include recipient",
                },
                task_id=task_id,
            )
            raise PermissionError(
                f"Agent '{sender_profile.agent_id}' is not authorized to message '{recipient}'."
            )

        safe_content = (
            self.redactor.redact_text(content)
            if self.redactor is not None
            else content
        )
        if not isinstance(safe_content, str) or not safe_content.strip():
            safe_content = "[REDACTED]"
        safe_metadata = (
            self.redactor.redact(dict(metadata))
            if self.redactor is not None
            else dict(metadata)
        )
        message = AgentMessage(
            sender=sender_profile.agent_id,
            recipient=recipient,
            content=safe_content,
            kind=kind,
            task_id=task_id,
            correlation_id=correlation_id,
            metadata=safe_metadata,
        )
        with self._lock:
            inbox = self._inboxes.setdefault(recipient, [])
            if len(inbox) >= self.inbox_limit:
                self._persist(
                    "message_rejected",
                    sender_profile.agent_id,
                    {
                        "recipient": recipient,
                        "kind": kind,
                        "reason": "recipient inbox full",
                    },
                    task_id=task_id,
                )
                raise AgentCommunicationError(
                    f"Recipient inbox is full for agent: {recipient}"
                )
            self._persist(
                "message_sent",
                sender_profile.agent_id,
                {
                    "message_id": message.message_id,
                    "sender": message.sender,
                    "recipient": message.recipient,
                    "kind": message.kind,
                    "correlation_id": message.correlation_id,
                    "content_chars": len(message.content),
                },
                task_id=task_id,
            )
            inbox.append(message)
            self._history.append(message)
            return message

    def receive(
        self,
        agent_id: str,
        *,
        limit: int = 10,
        remove: bool = True,
    ) -> list[AgentMessage]:
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit < 1
        ):
            raise ValueError("limit must be a positive integer.")
        if not isinstance(remove, bool):
            raise TypeError("remove must be a boolean.")
        profile = self.registry.require(agent_id, active=True)
        with self._lock:
            inbox = self._inboxes.get(profile.agent_id, [])
            messages = list(inbox[:limit])
            if not remove or not messages:
                return messages
            self._persist(
                "messages_received",
                profile.agent_id,
                {
                    "count": len(messages),
                    "message_ids": [message.message_id for message in messages],
                },
            )
            del inbox[: len(messages)]
            return messages

    def peek(self, agent_id: str, *, limit: int = 10) -> list[AgentMessage]:
        return self.receive(agent_id, limit=limit, remove=False)

    def pending(self, agent_id: str) -> int:
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ValueError("agent_id must be a non-empty string.")
        with self._lock:
            return len(self._inboxes.get(agent_id.strip(), []))

    def history(
        self,
        *,
        limit: int = 100,
        task_id: str | None = None,
        correlation_id: str | None = None,
        agent_id: str | None = None,
    ) -> list[AgentMessage]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        with self._lock:
            messages = list(self._history)
        if task_id is not None:
            messages = [m for m in messages if m.task_id == task_id]
        if correlation_id is not None:
            messages = [
                m for m in messages if m.correlation_id == correlation_id
            ]
        if agent_id is not None:
            messages = [
                m
                for m in messages
                if m.sender == agent_id or m.recipient == agent_id
            ]
        return messages[-limit:]
