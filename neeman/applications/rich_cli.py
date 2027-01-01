from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as get_pkg_version
from pathlib import Path
from typing import Any

from rich.align import Align
from rich.console import Console, Group
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Confirm
from rich.table import Table
from rich.text import Text

from neeman.config.paths import PathManager
from neeman.config.secrets import SecretManager
from neeman.core.task import TaskStatus
from neeman.logging.redactor import SecretRedactor
from neeman.tools.protocol import ToolApprovalContext

from .service import ApplicationService

try:
    NEEMAN_VERSION = get_pkg_version("neeman")
except PackageNotFoundError:
    NEEMAN_VERSION = "0.1.0"


console = Console()
approval_redactor = SecretRedactor()

InputFn = Callable[[str], str]


def _resolve_console(console: Console | None = None) -> Console:
    if console is not None:
        return console
    return globals()["console"]


def _read_input(
    prompt: str,
    console: Console,
    input_fn: InputFn | None,
) -> str:
    if input_fn is not None:
        return input_fn(prompt)
    return console.input(prompt)


def show_banner(console: Console | None = None) -> None:
    _resolve_console(console).clear()


def quick_commands_markup() -> str:
    return (
        "[dim]/model[/dim] 查看模型           [dim]/tasks[/dim] 查看任务\n"
        "[dim]/plan TASK_ID[/dim] 查看计划    [dim]/resume TASK_ID[/dim] 恢复任务\n"
        "[dim]/approve TASK_ID[/dim] 批准     [dim]/reject TASK_ID[/dim] 拒绝\n"
        "[dim]/revise TASK_ID STEP_ID 新描述  [/dim] 修改计划\n"
        "[dim]/resolve TASK_ID STEP_ID completed|retry[/dim] 处理中断\n"
        "[dim]/exit[/dim] 退出"
    )


NEEMAN_CLI_LOGO = (
    "█▄  █  ▀▀▀  ▀▀▀  █▄   ▄█  ▄▀▀▄  █▄  █\n"
    "█ ▀▄█  ▀▀▀  ▀▀▀  █ ▀▄▀ █  █▀▀█  █ ▀▄█\n"
    "▀   ▀  ▀▀▀  ▀▀▀  ▀     ▀  ▀  ▀  ▀   ▀"
)

NEEMAN_CLI_MONOGRAM = (
    "▛▚▌\n"
    "▌▚▟"
)


def _build_cli_logo(available_width: int) -> Group:
    """Render the clean NEEMAN block logo matching image 2 with subtitle."""
    logo_lines = NEEMAN_CLI_LOGO.splitlines()
    logo_width = max(len(line) for line in logo_lines)

    if available_width >= logo_width:
        logo_block = Text(NEEMAN_CLI_LOGO, style="bold bright_cyan", no_wrap=True)
    else:
        logo_block = Text(NEEMAN_CLI_MONOGRAM, style="bold bright_cyan", no_wrap=True)

    subtitle = Text("Are you ready?", style="italic dim bright_white", no_wrap=True)
    return Group(
        Align.center(logo_block),
        Text(""),
        Align.center(subtitle),
    )


def welcome_panel(
    *,
    protocol: str,
    model: str,
    planning_enabled: bool,
    cwd: str | None = None,
    version: str | None = None,
    console: Console | None = None,
) -> Panel:
    active_console = _resolve_console(console)
    resolved_version = version or NEEMAN_VERSION

    inner_width = max(56, active_console.width - 6)
    left_width = max(38, min(46, int(inner_width * 0.36)))

    layout = Table.grid(expand=True, padding=(0, 1))
    layout.add_column(width=left_width, vertical="middle", no_wrap=True)
    layout.add_column(ratio=1, vertical="top", overflow="fold")

    status_lines = [
        "[green]●[/green] Agent Runtime initialized",
        "[green]●[/green] Model Gateway initialized · "
        f"[green]{escape(model)}[/green]",
    ]
    if planning_enabled:
        status_lines.append("[green]●[/green] Planning Engine initialized")
    status_lines.append("[green]●[/green] Task recovery storage initialized")

    right_column = (
        "[dim]Autonomous Agent Platform · Plan · Execute · Accomplish[/dim]\n\n"
        + "\n".join(status_lines)
        + "\n"
        + (f"[dim]cwd: {escape(cwd)}[/dim]\n" if cwd else "")
        + "\n"
        "[bold cyan]快捷命令[/bold cyan]\n"
        + quick_commands_markup()
    )

    left_column = _build_cli_logo(max(10, left_width - 2))
    layout.add_row(left_column, right_column)

    return Panel(
        layout,
        title=f"[bold bright_cyan]NEEMAN[/bold bright_cyan] [dim]v{escape(resolved_version)}[/dim]",
        title_align="left",
        border_style="bright_yellow",
        padding=(1, 2),
        expand=True,
        width=int(active_console.width),
    )


def show_welcome_screen(
    *,
    protocol: str,
    model: str,
    planning_enabled: bool,
    console: Console | None = None,
) -> None:
    active_console = _resolve_console(console)
    active_console.print(
        welcome_panel(
            protocol=protocol,
            model=model,
            planning_enabled=planning_enabled,
            cwd=str(Path.cwd()),
            console=active_console,
        )
    )


def approve_tool_call(
    context: ToolApprovalContext,
    *,
    redactor: SecretRedactor | None = None,
    console: Console | None = None,
) -> bool:
    """Show trusted tool risk metadata and arguments before per-call approval."""
    active_console = _resolve_console(console)
    active_redactor = approval_redactor if redactor is None else redactor
    call = context.call
    side_effects = "\n".join(
        f"- {escape(item)}" for item in context.side_effects
    ) or "- Not declared"
    safe_arguments = escape(json.dumps(
        active_redactor.redact(call.arguments),
        ensure_ascii=False,
        indent=2,
        default=str,
    ))
    active_console.print(
        Panel(
            f"[bold]Tool:[/bold] [cyan]{escape(call.name)}[/cyan]\n"
            f"[bold]Risk:[/bold] [yellow]{escape(context.risk_level.upper())}[/yellow]\n"
            f"[bold]Description:[/bold] {escape(context.description)}\n"
            f"[bold]Declared side effects:[/bold]\n{side_effects}\n"
            f"[bold]Version:[/bold] {escape(context.version)}\n"
            f"[bold]Timeout:[/bold] {escape(str(context.timeout_seconds or 'default'))}\n"
            f"[bold]Idempotent:[/bold] {context.idempotent}\n"
            f"[bold]Declared permission:[/bold] {escape(str(context.declared_permission or 'unspecified'))}\n"
            f"[bold]Execution boundary:[/bold] {escape(context.execution_boundary)}\n"
            f"[bold]OS sandbox:[/bold] {escape(context.os_sandbox)}\n"
            f"[bold]Arguments:[/bold]\n{safe_arguments}",
            title="Tool execution approval required",
            border_style="yellow",
        )
    )
    return Confirm.ask(
        "Allow this tool call?",
        default=False,
        console=active_console,
    )


def _render_plan_for_review(task) -> str:
    declared = task.plan_approval.get("risk_summary", {}).get(
        "declared_tool_risk", {}
    )
    tool_names = [
        item["name"] for item in declared.get("tools", [])
    ]
    lines = [
        f"目标：{escape(task.goal)}",
        f"计划版本：r{task.plan.revision}",
        "",
        "执行步骤：",
    ]
    for index, step in enumerate(task.plan.steps, start=1):
        dependencies = (
            f"（依赖：{', '.join(step.depends_on)}）"
            if step.depends_on else ""
        )
        lines.append(
            f"  {index}. {escape(step.description)}{escape(dependencies)}"
        )
    if tool_names:
        lines.extend(
            [
                "",
                "可用工具："
                + ", ".join(escape(name) for name in tool_names)
                + "（执行时仍逐项按权限策略审批）",
            ]
        )
    lines.extend(
        [
            "",
            "说明：以上步骤尚未执行；计划文字不是经过验证的风险评估。",
        ]
    )
    return "\n".join(lines)


async def _prompt_plan_approval(
    runtime,
    task,
    *,
    console: Console | None = None,
    input_fn: InputFn | None = None,
) -> None:
    """Interactively confirm plan approval instead of requiring slash commands."""
    active_console = _resolve_console(console)
    active_console.print(
        Panel(
            _render_plan_for_review(task),
            title="[bold yellow]执行计划待确认[/bold yellow]",
            border_style="yellow",
        )
    )
    try:
        answer = _read_input(
            "[bold]是否批准并开始执行？[/bold] [dim][Y/n][/dim] ",
            active_console,
            input_fn,
        ).strip().lower()
    except (EOFError, KeyboardInterrupt):
        active_console.print(
            "[dim]未处理审批，任务保持待审批状态："
            f"{task.task_id}[/dim]"
        )
        return
    if answer in {"", "y", "yes", "是", "好", "批准", "执行", "同意"}:
        try:
            runtime.approve_plan(task.task_id)
        except Exception as exc:
            active_console.print(
                f"[red]{runtime.redactor.redact_text(str(exc))}[/red]"
            )
            return
        active_console.print("[green]已批准，开始执行。[/green]")
        await _run_task(
            runtime,
            task.task_id,
            console=active_console,
            input_fn=input_fn,
        )
        return
    if answer in {"n", "no", "否", "不", "拒绝", "取消"}:
        try:
            reason = _read_input(
                "[dim]拒绝原因（可留空）：[/dim] ",
                active_console,
                input_fn,
            ).strip()
        except (EOFError, KeyboardInterrupt):
            reason = ""
        try:
            runtime.reject_plan(task.task_id, reason or None)
            active_console.print("[yellow]已取消该任务。[/yellow]")
        except Exception as exc:
            active_console.print(
                f"[red]{runtime.redactor.redact_text(str(exc))}[/red]"
            )
        return
    active_console.print(
        "[dim]已保留待审批状态。之后可用 "
        f"/plan {task.task_id}、/approve {task.task_id}、"
        f"/resume {task.task_id} 处理。[/dim]"
    )


async def _run_task(
    runtime,
    task_id: str,
    *,
    console: Console | None = None,
    input_fn: InputFn | None = None,
) -> None:
    active_console = _resolve_console(console)
    active_console.print(f"[dim]Task ID: {task_id}[/dim]")
    active_console.print("\n[bold green]Neeman >[/bold green] ", end="")
    try:
        async for text in runtime.run_task_stream(task_id):
            current = runtime.get_task(task_id)
            if (
                current is not None
                and current.status == TaskStatus.WAITING_APPROVAL
                and current.plan is not None
                and text == runtime._plan_approval_prompt(current)
            ):
                continue
            active_console.print(
                text,
                end="",
                markup=False,
                highlight=False,
            )
        active_console.print("\n")
        current = runtime.get_task(task_id)
        if current is not None and current.status == TaskStatus.WAITING_APPROVAL:
            await _prompt_plan_approval(
                runtime,
                current,
                console=active_console,
                input_fn=input_fn,
            )
    except Exception as exc:
        safe_error = runtime.redactor.redact_text(str(exc))
        task = runtime.get_task(task_id)
        if task is not None and task.status.value == "paused":
            active_console.print(
                f"\n[yellow]Task paused; inspect and reconcile if needed: "
                f"{safe_error}[/yellow]\n"
            )
        else:
            active_console.print(f"\n[red]Task failed: {safe_error}[/red]\n")


async def run_rich_home(
    service: ApplicationService,
    *,
    console: Console | None = None,
    input_fn: InputFn | None = None,
) -> int:
    """Run the original Rich interactive home against a shared service."""

    global approval_redactor
    approval_redactor = service.redactor
    active_console = _resolve_console(console)
    runtime = service.runtime

    show_banner(active_console)
    model_info = runtime.get_model_info()
    show_welcome_screen(
        protocol=model_info["protocol"],
        model=model_info["model"],
        planning_enabled=runtime.planning_engine is not None,
        console=active_console,
    )

    while True:
        try:
            user_input = _read_input(
                "[bold bright_cyan]you > [/bold bright_cyan]",
                active_console,
                input_fn,
            ).strip()
        except (EOFError, KeyboardInterrupt):
            break

        if not user_input:
            continue
        if user_input == "/exit":
            break
        if user_input == "/model":
            info = runtime.get_model_info()
            active_console.print(
                Panel(
                    f"Protocol: [cyan]{info['protocol']}[/cyan]\n"
                    f"Model: [green]{info['model']}[/green]",
                    title="Current Model",
                    border_style="blue",
                )
            )
            continue
        if user_input == "/tasks":
            tasks = runtime.list_tasks()
            if not tasks:
                active_console.print("[dim]暂无任务[/dim]")
                continue
            for task in tasks:
                progress = ""
                if task.plan is not None:
                    completed = sum(
                        step.status.value == "completed"
                        for step in task.plan.steps
                    )
                    progress = (
                        f" | plan r{task.plan.revision} "
                        f"{completed}/{len(task.plan.steps)}"
                    )
                active_console.print(
                    f"{task.task_id} | {task.status.value}"
                    f"{progress} | {task.goal}"
                )
            continue
        if user_input.startswith("/plan "):
            task_id = user_input[len("/plan "):].strip()
            if not task_id:
                active_console.print("[yellow]用法：/plan TASK_ID[/yellow]")
                continue
            try:
                task = runtime.tasks.get(task_id) or runtime.load_task(task_id)
                if task.plan is None:
                    active_console.print("[dim]该任务尚无执行计划。[/dim]")
                else:
                    active_console.print(
                        f"[bold]Plan r{task.plan.revision}[/bold] "
                        f"| {task.plan.status.value}"
                    )
                    for index, step in enumerate(task.plan.steps, start=1):
                        dependencies = (
                            ", ".join(step.depends_on)
                            if step.depends_on else "none"
                        )
                        active_console.print(
                            f"{index}. [{step.status.value}] "
                            f"{step.description} "
                            f"(attempts {step.attempts}/{step.max_attempts}; "
                            f"depends on: {dependencies})"
                        )
                        if step.error:
                            active_console.print(
                                f"   [red]{runtime.redactor.redact_text(step.error)}[/red]"
                            )
                        if step.evidence:
                            safe_evidence = runtime.redactor.redact(step.evidence)
                            active_console.print(
                                "   [dim]Evidence: "
                                f"{json.dumps(safe_evidence, ensure_ascii=False, default=str)}"
                                "[/dim]"
                            )
            except Exception as exc:
                active_console.print(
                    f"[red]{runtime.redactor.redact_text(str(exc))}[/red]"
                )
            continue
        if user_input.startswith("/revise "):
            parts = user_input.split(maxsplit=3)
            if len(parts) != 4:
                active_console.print("[yellow]用法：/revise TASK_ID STEP_ID NEW_DESCRIPTION[/yellow]")
                continue
            try:
                task = runtime.revise_plan_step(parts[1], parts[2], parts[3])
                active_console.print(
                    f"[green]计划已修改为 r{task.plan.revision}；旧授权已失效。"
                    "请重新检查 /plan 并批准。[/green]"
                )
            except Exception as exc:
                active_console.print(f"[red]{runtime.redactor.redact_text(str(exc))}[/red]")
            continue
        if user_input.startswith("/approve "):
            task_id = user_input[len("/approve "):].strip()
            try:
                task = runtime.approve_plan(task_id)
                active_console.print(
                    f"[green]已批准计划 r{task.plan.revision}。"
                    f"请执行 /resume {task_id} 开始任务。[/green]"
                )
            except Exception as exc:
                active_console.print(f"[red]{runtime.redactor.redact_text(str(exc))}[/red]")
            continue
        if user_input.startswith("/reject "):
            parts = user_input.split(maxsplit=2)
            if len(parts) < 2:
                active_console.print("[yellow]用法：/reject TASK_ID [REASON][/yellow]")
                continue
            try:
                task = runtime.reject_plan(
                    parts[1], parts[2] if len(parts) > 2 else None
                )
                active_console.print(
                    f"[yellow]计划已拒绝，任务 {task.task_id} 已取消。[/yellow]"
                )
            except Exception as exc:
                active_console.print(f"[red]{runtime.redactor.redact_text(str(exc))}[/red]")
            continue
        if user_input.startswith("/resume "):
            task_id = user_input[len("/resume "):].strip()
            if not task_id:
                active_console.print("[yellow]用法：/resume TASK_ID[/yellow]")
                continue
            try:
                task = runtime.load_task(task_id)
                await _run_task(
                    runtime,
                    task.task_id,
                    console=active_console,
                    input_fn=input_fn,
                )
            except Exception as exc:
                active_console.print(
                    f"[red]{runtime.redactor.redact_text(str(exc))}[/red]"
                )
            continue
        if user_input.startswith("/resolve "):
            parts = user_input.split(maxsplit=4)
            if len(parts) < 4 or parts[3] not in {"completed", "retry"}:
                active_console.print(
                    "[yellow]用法：/resolve TASK_ID STEP_ID "
                    "completed|retry [RESULT][/yellow]"
                )
                continue
            task_id, step_id, decision = parts[1:4]
            result = parts[4] if len(parts) == 5 else None
            try:
                runtime.load_task(task_id)
                runtime.resolve_interrupted_step(
                    task_id,
                    step_id,
                    completed=(decision == "completed"),
                    result=result,
                )
                active_console.print("[green]中断步骤状态已更新。[/green]")
            except Exception as exc:
                active_console.print(
                    f"[red]{runtime.redactor.redact_text(str(exc))}[/red]"
                )
            continue

        task = await runtime.create_task(user_input)
        await _run_task(
            runtime,
            task.task_id,
            console=active_console,
            input_fn=input_fn,
        )
    return 0


def create_rich_service() -> ApplicationService:
    """Create the shared service for the Rich home with file logging."""
    return ApplicationService.create(
        configure_logging=True,
        approval_context_handler=approve_tool_call,
    )


def _print_initialization_error(
    exc: Exception,
    console: Console | None = None,
) -> None:
    active_console = _resolve_console(console)
    redactor = approval_redactor
    try:
        secret_manager = SecretManager(env_file=PathManager().env_file)
        redactor = SecretRedactor(secrets=secret_manager.get_secrets())
    except Exception:
        pass
    active_console.print(
        f"[red]Initialization failed: "
        f"{redactor.redact_text(str(exc))}[/red]"
    )


async def main_async(
    service: ApplicationService | None = None,
    *,
    console: Console | None = None,
    input_fn: InputFn | None = None,
) -> int:
    """Async Rich home entry compatible with the previous ``main.py:main``."""
    own_service = service is None
    if own_service:
        try:
            service = create_rich_service()
        except Exception as exc:
            _print_initialization_error(exc, console)
            return 0
    active_console = _resolve_console(console)
    try:
        return await run_rich_home(
            service,
            console=active_console,
            input_fn=input_fn,
        )
    finally:
        if own_service and service is not None:
            try:
                await service.close()
            finally:
                active_console.print("[dim]Neeman stopped.[/dim]")


def run_home_entry(
    service: ApplicationService | None = None,
    *,
    console: Console | None = None,
    input_fn: InputFn | None = None,
) -> int:
    """Synchronous entry used by the unified CLI for no-argument starts."""
    return asyncio.run(
        main_async(
            service,
            console=console,
            input_fn=input_fn,
        )
    )
