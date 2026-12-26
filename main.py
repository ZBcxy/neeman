import asyncio
import json

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm

from aether.config.loader import SettingsLoader
from aether.config.paths import PathManager
from aether.config.secrets import SecretManager
from aether.core.runtime import AgentRuntime
from aether.core.task_storage import TaskStorage
from aether.logging.redactor import SecretRedactor
from aether.logging.setup import setup_logging, shutdown_logging
from aether.tools.audit import AuditStorage
from aether.tools.protocol import ToolCall


console = Console()
approval_redactor = SecretRedactor()


def show_banner():
    console.clear()
    console.print(
        Panel(
            "[bold bright_cyan]AETHER[/bold bright_cyan] "
            "[bold white]AGENT[/bold white]\n"
            "[dim]Autonomous Agent Platform[/dim]\n"
            "[cyan]Plan · Execute · Accomplish[/cyan]",
            border_style="bright_blue",
            padding=(1, 3),
        )
    )


def approve_tool_call(call: ToolCall) -> bool:
    """在 CLI 中明确展示工具调用并请求用户逐次授权."""
    console.print(
        Panel(
            f"[bold]Tool:[/bold] [cyan]{call.name}[/cyan]\n"
            f"[bold]Arguments:[/bold]\n"
            f"{json.dumps(approval_redactor.redact(call.arguments), ensure_ascii=False, indent=2, default=str)}",
            title="Tool execution approval required",
            border_style="yellow",
        )
    )
    return Confirm.ask(
        "Allow this tool call?",
        default=False,
        console=console,
    )


async def _run_task(runtime: AgentRuntime, task_id: str) -> None:
    console.print(f"[dim]Task ID: {task_id}[/dim]")
    console.print("\n[bold green]Aether >[/bold green] ", end="")
    try:
        async for text in runtime.run_task_stream(task_id):
            console.print(
                text,
                end="",
                markup=False,
                highlight=False,
            )
        console.print("\n")
    except Exception as exc:
        safe_error = runtime.redactor.redact_text(str(exc))
        task = runtime.get_task(task_id)
        if task is not None and task.status.value == "paused":
            console.print(
                f"\n[yellow]Task paused; inspect and reconcile if needed: "
                f"{safe_error}[/yellow]\n"
            )
        else:
            console.print(f"\n[red]Task failed: {safe_error}[/red]\n")


async def main():
    show_banner()
    audit_storage = None
    task_storage = None

    try:
        settings = SettingsLoader().load()
        secret_manager = SecretManager(env_file=PathManager().env_file)
        approval_redactor.set_secrets(secret_manager.get_secrets())
        redactor = approval_redactor
        setup_logging(
            console=False,
            secret_manager=secret_manager,
            redactor=redactor,
        )
        database_path = PathManager().database_path(settings.storage.database)
        audit_storage = AuditStorage(database_path)
        task_storage = TaskStorage(database_path, redactor=redactor)
        runtime = AgentRuntime(
            settings=settings,
            approval_handler=approve_tool_call,
            audit_storage=audit_storage,
            task_storage=task_storage,
            secret_manager=secret_manager,
            redactor=redactor,
        )
    except Exception as exc:
        if task_storage is not None:
            task_storage.close()
        if audit_storage is not None:
            audit_storage.close()
        shutdown_logging()
        console.print(
            f"[red]Initialization failed: "
            f"{approval_redactor.redact_text(str(exc))}[/red]"
        )
        return

    model_info = runtime.get_model_info()
    console.print("[green]●[/green] Agent Runtime initialized")
    console.print("[green]●[/green] Model Gateway initialized")
    console.print(
        f"[dim]Provider: {model_info['provider']} | "
        f"Model: {model_info['model']}[/dim]"
    )
    if runtime.planning_engine is not None:
        console.print("[green]●[/green] Planning Engine initialized")
    console.print("[green]●[/green] Task recovery storage initialized")
    console.print("\n[bold]Aether is ready.[/bold]")
    console.print(
        "[dim]/model 查看模型 | /tasks 查看任务 | "
        "/resume TASK_ID 恢复任务 | /plan TASK_ID 查看计划 | "
        "/resolve TASK_ID STEP_ID completed|retry [RESULT] "
        "处理中断步骤 | /exit 退出[/dim]\n"
    )

    try:
        while True:
            try:
                user_input = console.input(
                    "[bold bright_cyan]you > [/bold bright_cyan]"
                ).strip()
            except (EOFError, KeyboardInterrupt):
                break

            if not user_input:
                continue
            if user_input == "/exit":
                break
            if user_input == "/model":
                info = runtime.get_model_info()
                console.print(
                    Panel(
                        f"Provider: [cyan]{info['provider']}[/cyan]\n"
                        f"Model: [green]{info['model']}[/green]",
                        title="Current Model",
                        border_style="blue",
                    )
                )
                continue
            if user_input == "/tasks":
                tasks = runtime.list_tasks()
                if not tasks:
                    console.print("[dim]暂无任务[/dim]")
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
                    console.print(
                        f"{task.task_id} | {task.status.value}"
                        f"{progress} | {task.goal}"
                    )
                continue
            if user_input.startswith("/plan "):
                task_id = user_input[len("/plan "):].strip()
                if not task_id:
                    console.print("[yellow]用法：/plan TASK_ID[/yellow]")
                    continue
                try:
                    task = runtime.tasks.get(task_id) or runtime.load_task(task_id)
                    if task.plan is None:
                        console.print("[dim]该任务尚无执行计划。[/dim]")
                    else:
                        console.print(
                            f"[bold]Plan r{task.plan.revision}[/bold] "
                            f"| {task.plan.status.value}"
                        )
                        for index, step in enumerate(task.plan.steps, start=1):
                            dependencies = (
                                ", ".join(step.depends_on)
                                if step.depends_on else "none"
                            )
                            console.print(
                                f"{index}. [{step.status.value}] "
                                f"{step.description} "
                                f"(attempts {step.attempts}/{step.max_attempts}; "
                                f"depends on: {dependencies})"
                            )
                            if step.error:
                                console.print(
                                    f"   [red]{runtime.redactor.redact_text(step.error)}[/red]"
                                )
                            if step.evidence:
                                safe_evidence = runtime.redactor.redact(step.evidence)
                                console.print(
                                    "   [dim]Evidence: "
                                    f"{json.dumps(safe_evidence, ensure_ascii=False, default=str)}"
                                    "[/dim]"
                                )
                except Exception as exc:
                    console.print(
                        f"[red]{runtime.redactor.redact_text(str(exc))}[/red]"
                    )
                continue
            if user_input.startswith("/resume "):
                task_id = user_input[len("/resume "):].strip()
                if not task_id:
                    console.print("[yellow]用法：/resume TASK_ID[/yellow]")
                    continue
                try:
                    task = runtime.load_task(task_id)
                    await _run_task(runtime, task.task_id)
                except Exception as exc:
                    console.print(
                        f"[red]{runtime.redactor.redact_text(str(exc))}[/red]"
                    )
                continue
            if user_input.startswith("/resolve "):
                parts = user_input.split(maxsplit=4)
                if len(parts) < 4 or parts[3] not in {"completed", "retry"}:
                    console.print(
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
                    console.print("[green]中断步骤状态已更新。[/green]")
                except Exception as exc:
                    console.print(
                        f"[red]{runtime.redactor.redact_text(str(exc))}[/red]"
                    )
                continue

            task = await runtime.create_task(user_input)
            await _run_task(runtime, task.task_id)
    finally:
        try:
            await runtime.close()
        finally:
            task_storage.close()
            audit_storage.close()
            shutdown_logging()
            console.print("[dim]Aether stopped.[/dim]")


if __name__ == "__main__":
    asyncio.run(main())
