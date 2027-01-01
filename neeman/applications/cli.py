"""Unified NE'EMAN application CLI for API, Web, Desktop and management."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import webbrowser
from pathlib import Path
from typing import Any, TextIO

from neeman import __version__
from neeman.config.loader import SettingsLoader
from neeman.config.paths import PathManager

from .api import ApplicationAPIServer
from .desktop import DesktopApplication
from .errors import ApplicationError
from .service import ApplicationService


def _configure_console_encoding() -> None:
    """Use UTF-8 for CLI output so localized help works on Windows."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                # Some embedded or redirected streams cannot be reconfigured.
                pass


class _OfflineModelGateway:
    """Inert model placeholder for management commands that do not run tasks."""

    protocol = "unavailable"
    model = "unconfigured"

    async def close(self) -> None:
        return None

    def get_model_info(self) -> dict[str, Any]:
        return {"protocol": self.protocol, "model": self.model}


def _emit_json(payload: Any, out: TextIO) -> None:
    print(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        file=out,
    )


def _parse_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _nested_patch(path: str, value: Any) -> dict[str, Any]:
    parts = [part for part in path.split(".") if part]
    if not parts:
        raise ApplicationError("Configuration path cannot be empty.")
    patch: dict[str, Any] = {}
    cursor = patch
    for part in parts[:-1]:
        cursor[part] = {}
        cursor = cursor[part]
    cursor[parts[-1]] = value
    return patch


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="neeman",
        description="NE'EMAN 统一应用入口（API / Web / Desktop / CLI 管理）",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="显示版本号并退出",
    )
    parser.add_argument(
        "--root",
        help="项目根目录（默认自动定位仓库根目录）",
    )
    parser.add_argument(
        "--config",
        help="settings.json 路径（可选）",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    for name in ("serve", "web"):
        sub = subparsers.add_parser(
            name,
            help="启动本地 API 服务" if name == "serve" else "启动并打开 Web 控制台",
        )
        sub.add_argument("--host", default="127.0.0.1")
        sub.add_argument("--port", type=int, default=8787)
        sub.add_argument("--token", default=None)

    desktop = subparsers.add_parser("desktop", help="启动桌面应用")
    desktop.add_argument("--host", default="127.0.0.1")
    desktop.add_argument("--port", type=int, default=8787)
    desktop.add_argument("--token", default=None)
    desktop.add_argument("--no-browser", action="store_true")
    desktop.add_argument("--no-native", action="store_true")

    chat = subparsers.add_parser("chat", help="通过统一服务进行对话/任务执行")
    chat.add_argument("goal", nargs="?")

    tasks = subparsers.add_parser("tasks", help="任务监控")
    task_sub = tasks.add_subparsers(dest="tasks_command", required=True)
    task_sub.add_parser("list")
    task_show = task_sub.add_parser("show")
    task_show.add_argument("task_id")
    task_create = task_sub.add_parser("create")
    task_create.add_argument("goal")
    task_create.add_argument("--run", action="store_true")
    task_run = task_sub.add_parser("run")
    task_run.add_argument("task_id")
    task_approve = task_sub.add_parser("approve")
    task_approve.add_argument("task_id")
    task_reject = task_sub.add_parser("reject")
    task_reject.add_argument("task_id")
    task_reject.add_argument("--reason", default=None)
    task_revise = task_sub.add_parser("revise")
    task_revise.add_argument("task_id")
    task_revise.add_argument("step_id")
    task_revise.add_argument("description")
    task_resolve = task_sub.add_parser("resolve")
    task_resolve.add_argument("task_id")
    task_resolve.add_argument("step_id")
    task_resolve.add_argument("decision", choices=["completed", "retry"])
    task_resolve.add_argument("--result", default=None)
    task_cancel = task_sub.add_parser("cancel")
    task_cancel.add_argument("task_id")
    task_cancel.add_argument("--reason", default=None)

    approvals = subparsers.add_parser("approvals", help="工具审批队列")
    approval_sub = approvals.add_subparsers(
        dest="approvals_command", required=True
    )
    approval_list = approval_sub.add_parser("list")
    approval_list.add_argument("--history", action="store_true")
    approval_approve = approval_sub.add_parser("approve")
    approval_approve.add_argument("request_id")
    approval_reject = approval_sub.add_parser("reject")
    approval_reject.add_argument("request_id")
    approval_reject.add_argument("--reason", default=None)

    agents = subparsers.add_parser("agents", help="Agent 管理")
    agent_sub = agents.add_subparsers(dest="agents_command", required=True)
    agent_list = agent_sub.add_parser("list")
    agent_list.add_argument("--include-disabled", action="store_true")
    agent_show = agent_sub.add_parser("show")
    agent_show.add_argument("agent_id")
    agent_register = agent_sub.add_parser("register")
    agent_register.add_argument("profile", help="AgentProfile JSON 或 @文件路径")
    agent_enable = agent_sub.add_parser("enable")
    agent_enable.add_argument("agent_id")
    agent_disable = agent_sub.add_parser("disable")
    agent_disable.add_argument("agent_id")
    agent_disable.add_argument("--reason", default=None)
    agent_unregister = agent_sub.add_parser("unregister")
    agent_unregister.add_argument("agent_id")
    agent_unregister.add_argument("--reason", default=None)

    config = subparsers.add_parser("config", help="配置管理")
    config_sub = config.add_subparsers(dest="config_command", required=True)
    config_sub.add_parser("show")
    config_set = config_sub.add_parser("set")
    config_set.add_argument("path", help="例如 runtime.max_tool_rounds")
    config_set.add_argument("value", help="JSON 值或普通字符串")
    config_secret_set = config_sub.add_parser("secret-set")
    config_secret_set.add_argument("name")
    config_secret_set.add_argument("value")
    config_secret_remove = config_sub.add_parser("secret-remove")
    config_secret_remove.add_argument("name")

    audit = subparsers.add_parser("audit", help="统一审计查询")
    audit_sub = audit.add_subparsers(dest="audit_command", required=True)
    audit_list = audit_sub.add_parser("list")
    audit_list.add_argument(
        "--kind",
        default="records",
        choices=["records", "agents", "lifecycle", "applications"],
    )
    audit_list.add_argument("--task-id", default=None)
    audit_list.add_argument("--agent-id", default=None)
    audit_list.add_argument("--tool-name", default=None)
    audit_list.add_argument("--status", default=None)
    audit_list.add_argument("--component", default=None)
    audit_list.add_argument("--action", default=None)
    audit_list.add_argument("--limit", type=int, default=100)
    audit_list.add_argument("--offset", type=int, default=0)

    return parser


def _command_needs_model(args: argparse.Namespace) -> bool:
    if args.command in {"serve", "web", "desktop", "chat"}:
        return True
    if args.command == "tasks" and args.tasks_command == "run":
        return True
    if (
        args.command == "tasks"
        and args.tasks_command == "create"
        and args.run
    ):
        return True
    return False


def _create_service(args: argparse.Namespace) -> ApplicationService:
    path_manager = (
        PathManager(args.root) if getattr(args, "root", None) else PathManager()
    )
    settings_loader = SettingsLoader(
        config_path=getattr(args, "config", None),
        path_manager=path_manager,
    )
    kwargs: dict[str, Any] = {
        "path_manager": path_manager,
        "settings_loader": settings_loader,
    }
    if not _command_needs_model(args):
        kwargs["model_gateway"] = _OfflineModelGateway()
    if getattr(args, "command", None) in {"serve", "web", "desktop"}:
        kwargs["configure_logging"] = True
    return ApplicationService.create(**kwargs)


def _prompt_line(prompt: str) -> str | None:
    try:
        return input(prompt)
    except (EOFError, KeyboardInterrupt):
        return None


def _handle_pending_approvals(
    service: ApplicationService,
    out: TextIO,
    *,
    interactive: bool,
) -> None:
    for request in service.approval_pending():
        context = request.get("context", {})
        call = context.get("call", {})
        if not interactive:
            service.resolve_approval(
                request["request_id"],
                False,
                actor="cli",
                reason="Non-interactive CLI does not approve tool calls.",
            )
            continue
        print(
            "\n工具调用审批请求：\n"
            f"  工具: {call.get('name')}\n"
            f"  风险: {context.get('risk_level')}\n"
            f"  描述: {context.get('description')}\n"
            f"  参数: {json.dumps(call.get('arguments', {}), ensure_ascii=False)}\n",
            file=out,
            flush=True,
        )
        answer = _prompt_line("是否允许该工具调用？[y/N] ")
        approved = (
            answer is not None
            and answer.strip().lower() in {"y", "yes", "是", "批准", "同意"}
        )
        service.resolve_approval(
            request["request_id"],
            approved,
            actor="cli",
            reason=None if approved else "Rejected by CLI user.",
        )


def _prompt_plan_approval(
    service: ApplicationService,
    task: dict[str, Any],
    out: TextIO,
) -> bool | None:
    print("\n执行计划待审批：", file=out)
    print(f"目标：{task.get('goal')}", file=out)
    plan = task.get("plan") or {}
    for index, step in enumerate(plan.get("steps", []), start=1):
        print(f"  {index}. [{step.get('step_id')}] {step.get('description')}", file=out)
    answer = _prompt_line("是否批准并开始执行？[Y/n] ")
    if answer is None:
        return None
    if answer.strip().lower() in {"", "y", "yes", "是", "批准", "同意"}:
        service.tasks.approve_task(task["task_id"])
        return True
    reason = _prompt_line("拒绝原因（可留空）：")
    service.tasks.reject_task(task["task_id"], reason or None)
    return False


def _drive_task(
    service: ApplicationService,
    task_id: str,
    out: TextIO,
    *,
    interactive: bool,
) -> dict[str, Any]:
    service.tasks.start_task(task_id)
    plan_prompted = False
    while True:
        _handle_pending_approvals(service, out, interactive=interactive)
        snapshot = service.tasks.wait_task(task_id, timeout=0.0)
        if snapshot.get("running"):
            time.sleep(0.05)
            continue
        if snapshot.get("status") == "waiting_approval" and not plan_prompted:
            plan_prompted = True
            if not interactive:
                return snapshot
            decision = _prompt_plan_approval(service, snapshot, out)
            if decision is True:
                service.tasks.start_task(task_id)
                continue
            return service.tasks.get_task_detail(task_id)
        return snapshot


def _run_chat_goal(
    service: ApplicationService,
    goal: str,
    out: TextIO,
) -> dict[str, Any]:
    task = asyncio.run(service.tasks.create_task(goal))
    final = _drive_task(service, task["task_id"], out, interactive=True)
    _emit_json(final, out)
    return final


def _run_interactive_chat(
    service: ApplicationService,
    out: TextIO,
) -> int:
    print(
        "NE'EMAN CLI（共享 Runtime 授权与审计）。输入 /exit 退出。",
        file=out,
    )
    while True:
        goal = _prompt_line("you > ")
        if goal is None or goal.strip() == "/exit":
            return 0
        if not goal.strip():
            continue
        try:
            _run_chat_goal(service, goal.strip(), out)
        except Exception as exc:
            message = service.redactor.redact_text(str(exc))
            print(f"错误：{message}", file=sys.stderr)


def _handle_serve(args: argparse.Namespace, out: TextIO) -> int:
    service = None
    own_service = False
    try:
        service = getattr(args, "_service", None)
        if service is None:
            service = _create_service(args)
            own_service = True
        server = ApplicationAPIServer(
            service,
            host=args.host,
            port=args.port,
            token=args.token,
        )
        print(f"NE'EMAN API/Web 已启动：{server.url}", file=out, flush=True)
        print(f"访问令牌：{server.token}", file=out, flush=True)
        print(f"Web 控制台：{server.web_url}", file=out, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
        return 0
    finally:
        if own_service and service is not None:
            asyncio.run(service.close())


def _handle_web(args: argparse.Namespace, out: TextIO) -> int:
    service = None
    own_service = False
    try:
        service = getattr(args, "_service", None)
        if service is None:
            service = _create_service(args)
            own_service = True
        server = ApplicationAPIServer(
            service,
            host=args.host,
            port=args.port,
            token=args.token,
        )
        server.start_background()
        print(f"Web 控制台：{server.web_url}", file=out, flush=True)
        try:
            webbrowser.open(server.web_url)
        except Exception:
            pass
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
        return 0
    finally:
        if own_service and service is not None:
            asyncio.run(service.close())


def _handle_desktop(args: argparse.Namespace, out: TextIO) -> int:
    service = None
    own_service = False
    desktop = None
    try:
        service = getattr(args, "_service", None)
        if service is None:
            service = _create_service(args)
            own_service = True
        desktop = DesktopApplication(
            service,
            host=args.host,
            port=args.port,
            token=args.token,
        )
        desktop.launch(
            open_browser=not args.no_browser,
            native_window=not args.no_native,
            block=False,
        )
        print(f"桌面服务已启动：{desktop.url}", file=out, flush=True)
        if not desktop.native_window_ran:
            print(
                "按下 Ctrl+C 退出桌面服务。",
                file=out,
                flush=True,
            )
            try:
                desktop.wait()
            except KeyboardInterrupt:
                pass
        return 0
    finally:
        if desktop is not None:
            desktop.close()
        if own_service and service is not None:
            asyncio.run(service.close())


def _handle_tasks(
    args: argparse.Namespace,
    service: ApplicationService,
    out: TextIO,
) -> int:
    action = args.tasks_command
    if action == "list":
        _emit_json({"tasks": service.tasks.list_tasks()}, out)
    elif action == "show":
        _emit_json(service.tasks.get_task_detail(args.task_id), out)
    elif action == "create":
        task = asyncio.run(service.tasks.create_task(args.goal))
        if args.run:
            task = _drive_task(
                service, task["task_id"], out, interactive=False
            )
        _emit_json(task, out)
    elif action == "run":
        task = _drive_task(
            service, args.task_id, out, interactive=False
        )
        _emit_json(task, out)
    elif action == "approve":
        _emit_json(service.tasks.approve_task(args.task_id), out)
    elif action == "reject":
        _emit_json(
            service.tasks.reject_task(args.task_id, args.reason), out
        )
    elif action == "revise":
        _emit_json(
            service.tasks.revise_task_step(
                args.task_id, args.step_id, args.description
            ),
            out,
        )
    elif action == "resolve":
        _emit_json(
            service.tasks.resolve_interrupted_step(
                args.task_id,
                args.step_id,
                completed=(args.decision == "completed"),
                result=args.result,
            ),
            out,
        )
    elif action == "cancel":
        _emit_json(
            service.tasks.cancel_task(args.task_id, args.reason), out
        )
    return 0


def _handle_approvals(
    args: argparse.Namespace,
    service: ApplicationService,
    out: TextIO,
) -> int:
    action = args.approvals_command
    if action == "list":
        payload = {"pending": service.approval_pending()}
        if args.history:
            payload["history"] = service.approval_history()
        _emit_json(payload, out)
    elif action == "approve":
        _emit_json(
            service.resolve_approval(
                args.request_id, True, actor="cli"
            ),
            out,
        )
    elif action == "reject":
        _emit_json(
            service.resolve_approval(
                args.request_id,
                False,
                actor="cli",
                reason=args.reason,
            ),
            out,
        )
    return 0


def _handle_agents(
    args: argparse.Namespace,
    service: ApplicationService,
    out: TextIO,
) -> int:
    action = args.agents_command
    if action == "list":
        _emit_json(
            {
                "agents": service.agents.list_agents(
                    include_disabled=args.include_disabled
                )
            },
            out,
        )
    elif action == "show":
        _emit_json(service.get_agent_detail(args.agent_id), out)
    elif action == "register":
        raw = args.profile
        if raw.startswith("@"):
            raw = Path(raw[1:]).read_text(encoding="utf-8")
        try:
            profile_data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ApplicationError(
                f"Invalid agent profile JSON: {exc}"
            ) from exc
        _emit_json(
            service.agents.register_agent(profile_data, actor="cli"),
            out,
        )
    elif action == "enable":
        _emit_json(
            service.agents.enable_agent(args.agent_id, actor="cli"), out
        )
    elif action == "disable":
        _emit_json(
            service.agents.disable_agent(
                args.agent_id, actor="cli", reason=args.reason
            ),
            out,
        )
    elif action == "unregister":
        _emit_json(
            service.agents.unregister_agent(
                args.agent_id, actor="cli", reason=args.reason
            ),
            out,
        )
    return 0


def _handle_config(
    args: argparse.Namespace,
    service: ApplicationService,
    out: TextIO,
) -> int:
    action = args.config_command
    if action == "show":
        _emit_json(service.configuration.snapshot(), out)
    elif action == "set":
        patch = _nested_patch(args.path, _parse_value(args.value))
        _emit_json(
            service.configuration.update_settings(patch, actor="cli"),
            out,
        )
    elif action == "secret-set":
        _emit_json(
            service.configuration.set_secret(
                args.name, args.value, actor="cli"
            ),
            out,
        )
    elif action == "secret-remove":
        _emit_json(
            service.configuration.remove_secret(args.name, actor="cli"),
            out,
        )
    return 0


def _handle_audit(
    args: argparse.Namespace,
    service: ApplicationService,
    out: TextIO,
) -> int:
    filters: dict[str, Any] = {}
    if args.task_id is not None:
        filters["task_id"] = args.task_id
    if args.agent_id is not None:
        filters["agent_id"] = args.agent_id
    if args.tool_name is not None:
        filters["tool_name"] = args.tool_name
    if args.status is not None:
        filters["status"] = args.status
    if args.component is not None:
        filters["component"] = args.component
    if args.action is not None:
        filters["action"] = args.action
    if args.kind == "records":
        filters["limit"] = args.limit
        filters["offset"] = args.offset
    elif args.kind == "applications":
        filters["limit"] = args.limit
    events = service.audit_events(args.kind, **filters)
    _emit_json({"kind": args.kind, "events": events}, out)
    return 0


def main(
    argv: list[str] | None = None,
    *,
    service: ApplicationService | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """CLI entry point. Accepts an injected shared ApplicationService for tests."""
    _configure_console_encoding()
    output = out or sys.stdout
    error_output = err or sys.stderr
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments:
        from . import rich_cli

        return rich_cli.run_home_entry(service=service)
    parser = _build_parser()
    args = parser.parse_args(arguments)
    if service is not None:
        args._service = service
    own_service = False
    active_service: ApplicationService | None = service
    try:
        if args.command == "serve":
            return _handle_serve(args, output)
        if args.command == "web":
            return _handle_web(args, output)
        if args.command == "desktop":
            return _handle_desktop(args, output)
        if active_service is None:
            active_service = _create_service(args)
            own_service = True
        if args.command == "chat":
            if args.goal:
                _run_chat_goal(active_service, args.goal, output)
                return 0
            return _run_interactive_chat(active_service, output)
        if args.command == "tasks":
            return _handle_tasks(args, active_service, output)
        if args.command == "approvals":
            return _handle_approvals(args, active_service, output)
        if args.command == "agents":
            return _handle_agents(args, active_service, output)
        if args.command == "config":
            return _handle_config(args, active_service, output)
        if args.command == "audit":
            return _handle_audit(args, active_service, output)
        raise ApplicationError(f"Unknown command: {args.command}")
    except ApplicationError as exc:
        print(f"错误：{exc}", file=error_output)
        return 1
    except Exception as exc:
        message = str(exc)
        if active_service is not None:
            message = active_service.redactor.redact_text(message)
        print(f"错误：{message}", file=error_output)
        return 1
    finally:
        # Handlers serve/web/desktop manage their own created service lifecycle.
        if (
            own_service
            and active_service is not None
            and args.command not in {"serve", "web", "desktop"}
        ):
            asyncio.run(active_service.close())


if __name__ == "__main__":
    raise SystemExit(main())
