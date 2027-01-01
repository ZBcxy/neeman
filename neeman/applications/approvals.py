"""Thread-safe broker for per-tool approvals shared by all application UIs."""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from concurrent.futures import Future
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from neeman.logging.redactor import SecretRedactor
from neeman.tools.protocol import ToolApprovalContext

from .errors import ConflictError, NotFoundError


class ToolApprovalBroker:
    """Relay tool approval requests from any execution loop to any UI surface.

    The runtime's tool controller calls :meth:`request` from its execution
    loop. The request waits on a thread-safe future until a CLI, web or
    desktop client resolves the same request through :meth:`resolve`. All
    responses are redacted before they are exposed to UI clients.
    """

    def __init__(
        self,
        *,
        redactor: SecretRedactor | None = None,
        history_limit: int = 50,
    ) -> None:
        if redactor is not None and not isinstance(redactor, SecretRedactor):
            raise TypeError("redactor must be a SecretRedactor instance or None.")
        if (
            isinstance(history_limit, bool)
            or not isinstance(history_limit, int)
            or history_limit < 1
        ):
            raise ValueError("history_limit must be a positive integer.")
        self.redactor = redactor or SecretRedactor()
        self._lock = threading.RLock()
        self._pending: dict[str, dict[str, Any]] = {}
        self._futures: dict[str, Future[bool]] = {}
        self._history: deque[dict[str, Any]] = deque(maxlen=history_limit)

    async def request(self, context: ToolApprovalContext) -> bool:
        """Wait for a human decision for one tool approval context."""
        if not isinstance(context, ToolApprovalContext):
            raise TypeError("context must be a ToolApprovalContext instance.")
        request_id = str(uuid4())
        now = datetime.now(timezone.utc).isoformat()
        safe_context = self.redactor.redact(context.to_dict())
        entry = {
            "request_id": request_id,
            "created_at": now,
            "status": "pending",
            "decision": None,
            "decided_at": None,
            "actor": None,
            "reason": None,
            "context": safe_context,
        }
        future: Future[bool] = Future()
        with self._lock:
            self._pending[request_id] = entry
            self._futures[request_id] = future
        try:
            return bool(await asyncio.wrap_future(future))
        finally:
            with self._lock:
                self._futures.pop(request_id, None)
                pending = self._pending.pop(request_id, None)
                if pending is not None:
                    pending["status"] = "abandoned"
                    pending["decided_at"] = datetime.now(timezone.utc).isoformat()
                    self._history.append(dict(pending))

    def list_pending(self) -> list[dict[str, Any]]:
        """Return pending approval requests in creation order."""
        with self._lock:
            entries = [
                self._copy_entry(entry)
                for entry in sorted(
                    self._pending.values(), key=lambda item: item["created_at"]
                )
            ]
        return entries

    def history(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return the most recent resolved approval requests."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        with self._lock:
            entries = [self._copy_entry(entry) for entry in self._history]
        return entries[-limit:]

    def count_pending(self) -> int:
        with self._lock:
            return len(self._pending)

    def resolve(
        self,
        request_id: str,
        approved: bool,
        *,
        actor: str = "api",
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Resolve a pending tool approval and unblock its execution."""
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("request_id must be a non-empty string.")
        if not isinstance(approved, bool):
            raise TypeError("approved must be a boolean.")
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("actor must be a non-empty string.")
        if reason is not None and not isinstance(reason, str):
            raise TypeError("reason must be a string or None.")
        safe_reason = (
            self.redactor.redact_text(reason) if reason is not None else None
        )
        request_id = request_id.strip()
        with self._lock:
            entry = self._pending.get(request_id)
            future = self._futures.get(request_id)
            if entry is None or future is None:
                raise NotFoundError(
                    f"Tool approval request not found: {request_id}"
                )
            if future.done():
                raise ConflictError(
                    f"Tool approval request already decided: {request_id}"
                )
            entry = dict(entry)
            entry.update({
                "status": "approved" if approved else "rejected",
                "decision": approved,
                "decided_at": datetime.now(timezone.utc).isoformat(),
                "actor": actor.strip(),
                "reason": safe_reason,
            })
            self._pending.pop(request_id, None)
            self._futures.pop(request_id, None)
            self._history.append(dict(entry))
            future.set_result(approved)
            return self._copy_entry(entry)

    def close(self) -> None:
        """Fail closed by rejecting every pending request."""
        with self._lock:
            now = datetime.now(timezone.utc).isoformat()
            for request_id, entry in list(self._pending.items()):
                entry = dict(entry)
                entry.update({
                    "status": "rejected",
                    "decision": False,
                    "decided_at": now,
                    "actor": "system",
                    "reason": "Application is shutting down.",
                })
                self._history.append(dict(entry))
                future = self._futures.pop(request_id, None)
                if future is not None and not future.done():
                    future.set_result(False)
            self._pending.clear()

    def _copy_entry(self, entry: dict[str, Any]) -> dict[str, Any]:
        return self.redactor.redact({
            **entry,
            "context": dict(entry["context"]),
        })
