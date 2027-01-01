"""Local authenticated JSON API and static web console server."""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

from .errors import (
    ApplicationError,
    AuthenticationError,
    NotFoundError,
    PayloadTooLargeError,
    PermissionDeniedError,
    ValidationError,
)
from .service import ApplicationService
from .web import app_css, app_js, index_html

MAX_BODY_BYTES = 1024 * 1024

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "connect-src 'self'; img-src 'self' data:; object-src 'none'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _ApplicationHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    timeout = 0.1


class _RequestHandler(BaseHTTPRequestHandler):
    server_version = "NeemanApplications/1.0"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        return

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def do_HEAD(self) -> None:  # noqa: N802
        self._dispatch("HEAD")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send_error(
            ApplicationError(
                "Cross-origin requests are not enabled.",
                code="method_not_allowed",
                status_code=405,
            )
        )

    @property
    def _service(self) -> ApplicationService:
        return self.server.application_service  # type: ignore[attr-defined]

    @property
    def _redactor(self) -> Any:
        return getattr(self.server, "application_redactor", None)

    def _dispatch(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if method in {"GET", "HEAD"} and path in {
                "/",
                "/index.html",
                "/app.css",
                "/app.js",
                "/favicon.ico",
            }:
                self._serve_static(path, head=(method == "HEAD"))
                return
            if not path.startswith("/api"):
                raise NotFoundError("Endpoint not found.")
            self._authenticate()
            if method == "HEAD":
                raise ApplicationError(
                    "HEAD is not supported for API routes.",
                    code="method_not_allowed",
                    status_code=405,
                )
            status, payload = self._route(method, path, parsed.query)
            self._send_json(status, payload)
        except ApplicationError as exc:
            self._send_error(exc)
        except PermissionError as exc:
            self._send_error(PermissionDeniedError(str(exc)))
        except KeyError as exc:
            self._send_error(NotFoundError(f"Resource not found: {exc}"))
        except (ValueError, TypeError) as exc:
            self._send_error(ValidationError(str(exc)))
        except Exception as exc:  # noqa: BLE001 - API boundary error handling
            message = str(exc)
            if self._redactor is not None:
                message = self._redactor.redact_text(message)
            self._send_json(
                500,
                {
                    "error": {
                        "code": "internal_error",
                        "message": message or "Internal application error.",
                    }
                },
            )

    def _authenticate(self) -> None:
        expected = getattr(self.server, "application_token", None)
        supplied = ""
        authorization = self.headers.get("Authorization", "")
        if authorization.lower().startswith("bearer "):
            supplied = authorization[7:].strip()
        if not supplied:
            supplied = self.headers.get("X-Neeman-Token", "").strip()
        if not supplied or not expected or not hmac.compare_digest(supplied, expected):
            raise AuthenticationError("Missing or invalid API token.")

    def _read_json(self, *, required: bool = False) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length else 0
        except ValueError as exc:
            raise ValidationError("Invalid Content-Length header.") from exc
        if length < 0:
            raise ValidationError("Invalid Content-Length header.")
        if length > MAX_BODY_BYTES:
            raise PayloadTooLargeError(
                f"Request body exceeds {MAX_BODY_BYTES} bytes."
            )
        if length == 0:
            if required:
                raise ValidationError("A JSON request body is required.")
            return {}
        content_type = self.headers.get("Content-Type", "")
        if not content_type.lower().split(";")[0].strip() == "application/json":
            raise ApplicationError(
                "Content-Type must be application/json.",
                code="unsupported_media_type",
                status_code=415,
            )
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValidationError("Incomplete request body.")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("Invalid JSON request body.") from exc
        if not isinstance(payload, dict):
            raise ValidationError("Request body must be a JSON object.")
        return payload

    @staticmethod
    def _query_value(query: str, name: str) -> str | None:
        values = parse_qs(query, keep_blank_values=True).get(name)
        if not values:
            return None
        return values[-1]

    def _query_bool(self, query: str, name: str, default: bool = False) -> bool:
        raw = self._query_value(query, name)
        if raw is None:
            return default
        lowered = raw.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
        raise ValidationError(f"Query parameter '{name}' must be a boolean.")

    def _query_int(
        self,
        query: str,
        name: str,
        default: int,
        *,
        minimum: int = 0,
    ) -> int:
        raw = self._query_value(query, name)
        if raw is None:
            return default
        try:
            value = int(raw)
        except ValueError as exc:
            raise ValidationError(
                f"Query parameter '{name}' must be an integer."
            ) from exc
        if value < minimum:
            raise ValidationError(
                f"Query parameter '{name}' must be >= {minimum}."
            )
        return value

    def _route(
        self,
        method: str,
        path: str,
        query: str,
    ) -> tuple[int, dict[str, Any]]:
        service = self._service
        parts = [unquote(part) for part in path.strip("/").split("/") if part]
        if not parts or parts[0] != "api":
            raise NotFoundError("Endpoint not found.")
        parts = parts[1:]

        if parts == ["health"] and method == "GET":
            return 200, service.health()
        if parts == ["overview"] and method == "GET":
            return 200, service.overview()
        if parts == ["tools"] and method == "GET":
            return 200, {"tools": service.list_tools()}

        if parts == ["tasks"]:
            if method == "GET":
                return 200, {"tasks": service.tasks.list_tasks()}
            if method == "POST":
                body = self._read_json(required=True)
                task = asyncio.run(
                    service.tasks.create_task(body.get("goal"))
                )
                return 201, {"task": task}

        if len(parts) >= 2 and parts[0] == "tasks":
            task_id = parts[1]
            if len(parts) == 2 and method == "GET":
                return 200, {"task": service.tasks.get_task_detail(task_id)}
            if len(parts) == 3:
                action = parts[2]
                if action == "audit" and method == "GET":
                    return 200, {
                        "records": service.tasks.task_audit(task_id)
                    }
                if method == "POST":
                    if action == "run":
                        body = self._read_json(required=False)
                        background = body.get("background", True)
                        if not isinstance(background, bool):
                            raise ValidationError(
                                "background must be a boolean."
                            )
                        if background:
                            snapshot = service.tasks.start_task(task_id)
                            return 202, {
                                "task": snapshot,
                                "started": True,
                            }
                        snapshot = asyncio.run(
                            service.tasks.run_task(task_id)
                        )
                        return 200, {"task": snapshot}
                    if action == "approve":
                        return 200, {
                            "task": service.tasks.approve_task(task_id)
                        }
                    if action == "reject":
                        body = self._read_json(required=False)
                        return 200, {
                            "task": service.tasks.reject_task(
                                task_id,
                                body.get("reason"),
                            )
                        }
                    if action == "revise":
                        body = self._read_json(required=True)
                        return 200, {
                            "task": service.tasks.revise_task_step(
                                task_id,
                                body.get("step_id"),
                                body.get("description"),
                            )
                        }
                    if action == "resolve":
                        body = self._read_json(required=True)
                        completed = body.get("completed")
                        if not isinstance(completed, bool):
                            raise ValidationError(
                                "completed must be a boolean."
                            )
                        return 200, {
                            "task": service.tasks.resolve_interrupted_step(
                                task_id,
                                body.get("step_id"),
                                completed=completed,
                                result=body.get("result"),
                            )
                        }
                    if action == "cancel":
                        body = self._read_json(required=False)
                        return 200, {
                            "task": service.tasks.cancel_task(
                                task_id,
                                body.get("reason"),
                            )
                        }

        if parts == ["approvals"] and method == "GET":
            include_history = self._query_bool(
                query, "include_history", False
            )
            payload: dict[str, Any] = {
                "pending": service.approval_pending()
            }
            if include_history:
                payload["history"] = service.approval_history(
                    limit=self._query_int(query, "history_limit", 20, minimum=1)
                )
            return 200, payload
        if (
            len(parts) == 3
            and parts[0] == "approvals"
            and parts[2] == "decision"
            and method == "POST"
        ):
            body = self._read_json(required=True)
            approved = body.get("approved")
            if not isinstance(approved, bool):
                raise ValidationError("approved must be a boolean.")
            resolved = service.resolve_approval(
                parts[1],
                approved,
                actor="api",
                reason=body.get("reason"),
            )
            return 200, {"approval": resolved}

        if parts == ["agents"]:
            if method == "GET":
                include_disabled = self._query_bool(
                    query, "include_disabled", False
                )
                return 200, {
                    "agents": service.agents.list_agents(
                        include_disabled=include_disabled
                    )
                }
            if method == "POST":
                body = self._read_json(required=True)
                created = service.agents.register_agent(body, actor="api")
                return 201, {"agent": created}
        if len(parts) >= 2 and parts[0] == "agents":
            agent_id = parts[1]
            if len(parts) == 2:
                if method == "GET":
                    return 200, {
                        "agent": service.get_agent_detail(agent_id)
                    }
                if method == "DELETE":
                    body = self._read_json(required=False)
                    removed = service.agents.unregister_agent(
                        agent_id,
                        actor="api",
                        reason=body.get("reason"),
                    )
                    return 200, {"agent": removed, "removed": True}
            if len(parts) == 3 and method == "POST":
                if parts[2] == "enable":
                    return 200, {
                        "agent": service.agents.enable_agent(
                            agent_id, actor="api"
                        )
                    }
                if parts[2] == "disable":
                    body = self._read_json(required=False)
                    return 200, {
                        "agent": service.agents.disable_agent(
                            agent_id,
                            actor="api",
                            reason=body.get("reason"),
                        )
                    }

        if parts == ["config"]:
            if method == "GET":
                return 200, service.configuration.snapshot()
            if method == "PATCH":
                body = self._read_json(required=True)
                return 200, {
                    "configuration": service.configuration.update_settings(
                        body, actor="api"
                    )
                }
        if (
            parts == ["config", "secrets"]
            and method == "POST"
        ):
            body = self._read_json(required=True)
            return 200, {
                "updated": True,
                "configuration": service.configuration.set_secret(
                    body.get("name"),
                    body.get("value"),
                    actor="api",
                ),
            }
        if (
            len(parts) == 3
            and parts[0] == "config"
            and parts[1] == "secrets"
            and method == "DELETE"
        ):
            result = service.configuration.remove_secret(
                parts[2], actor="api"
            )
            return 200, {
                "removed": result["removed"],
                "configuration": result["configuration"],
            }

        if parts == ["audit"] and method == "GET":
            kind = self._query_value(query, "kind") or "records"
            filters: dict[str, Any] = {}
            for name in (
                "task_id",
                "tool_name",
                "status",
                "agent_id",
                "action",
                "component",
            ):
                value = self._query_value(query, name)
                if value is not None:
                    filters[name] = value
            if kind == "records":
                filters["limit"] = self._query_int(
                    query, "limit", 100, minimum=1
                )
                filters["offset"] = self._query_int(
                    query, "offset", 0, minimum=0
                )
            elif kind == "applications":
                filters["limit"] = self._query_int(
                    query, "limit", 100, minimum=1
                )
            events = service.audit_events(kind, **filters)
            return 200, {"kind": kind, "events": events}

        raise NotFoundError("Endpoint not found.")

    def _serve_static(self, path: str, *, head: bool) -> None:
        if path in {"/", "/index.html"}:
            self._send_bytes(
                200,
                "text/html; charset=utf-8",
                index_html().encode("utf-8"),
                head=head,
            )
            return
        if path == "/app.css":
            self._send_bytes(
                200,
                "text/css; charset=utf-8",
                app_css().encode("utf-8"),
                head=head,
            )
            return
        if path == "/app.js":
            self._send_bytes(
                200,
                "application/javascript; charset=utf-8",
                app_js().encode("utf-8"),
                head=head,
            )
            return
        self.send_response(204)
        self._send_security_headers()
        self.end_headers()

    def _send_security_headers(self) -> None:
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        data: bytes,
        *,
        head: bool = False,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self._send_security_headers()
        self.end_headers()
        if not head:
            self.wfile.write(data)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        safe_payload = payload
        if self._redactor is not None:
            safe_payload = self._redactor.redact(payload)
        data = json.dumps(
            safe_payload,
            ensure_ascii=False,
            default=str,
        ).encode("utf-8")
        self._send_bytes(
            status,
            "application/json; charset=utf-8",
            data,
        )

    def _send_error(self, exc: ApplicationError) -> None:
        message = str(exc)
        if self._redactor is not None:
            message = self._redactor.redact_text(message)
        body = {"error": {"code": exc.code, "message": message}}
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(exc.status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if exc.status_code == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(data)


class ApplicationAPIServer:
    """Authenticated localhost HTTP server for the unified application API."""

    def __init__(
        self,
        service: ApplicationService,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        token: str | None = None,
        allow_non_loopback: bool = False,
    ) -> None:
        if not isinstance(service, ApplicationService):
            raise TypeError("service must be an ApplicationService instance.")
        if not isinstance(host, str) or not host.strip():
            raise ValueError("host must be a non-empty string.")
        host = host.strip()
        if not _is_loopback(host) and not allow_non_loopback:
            raise ValueError(
                "Application API must bind to a loopback address unless "
                "allow_non_loopback=True is explicitly set."
            )
        if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
            raise ValueError("port must be an integer between 0 and 65535.")
        if token is None:
            token = secrets.token_urlsafe(32)
        if not isinstance(token, str) or not token.strip():
            raise ValueError("token must be a non-empty string or None.")
        self.service = service
        self.host = host
        self.token = token.strip()
        self._closed = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        server_class = _ApplicationHTTPServer
        if ":" in host:
            class _IPv6Server(_ApplicationHTTPServer):
                address_family = socket.AF_INET6
            server_class = _IPv6Server
        self._httpd = server_class((host, port), _RequestHandler)
        self._httpd.application_service = service  # type: ignore[attr-defined]
        self._httpd.application_token = self.token  # type: ignore[attr-defined]
        self._httpd.application_redactor = service.redactor  # type: ignore[attr-defined]
        self.port = int(self._httpd.server_address[1])

    @property
    def url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}"

    @property
    def web_url(self) -> str:
        return f"{self.url}/#token={quote(self.token, safe='')}"

    def _serve_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._httpd.handle_request()
            except OSError:
                if self._stop_event.is_set():
                    break
                raise

    def serve_forever(self) -> None:
        """Block until shutdown() is called."""
        if self._closed:
            raise RuntimeError("Server is already closed.")
        self._serve_loop()

    def start_background(self) -> threading.Thread:
        if self._closed:
            raise RuntimeError("Server is already closed.")
        if self._thread is not None and self._thread.is_alive():
            return self._thread
        self._stop_event.clear()
        thread = threading.Thread(
            target=self._serve_loop,
            name="neeman-application-api",
            daemon=True,
        )
        self._thread = thread
        thread.start()
        return thread

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop_event.set()
        thread = self._thread
        if (
            thread is not None
            and thread.is_alive()
            and thread is not threading.current_thread()
        ):
            thread.join(timeout=3.0)
        self._httpd.server_close()

    def close(self) -> None:
        self.shutdown()
