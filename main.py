import asyncio
import json

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm

from aether.config.loader import SettingsLoader
from aether.config.paths import PathManager
from aether.config.secrets import SecretManager
from aether.core.runtime import AgentRuntime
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


async def main():
    show_banner()
    audit_storage = None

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
        audit_storage = AuditStorage(
            PathManager().database_path(settings.storage.database)
        )
        runtime = AgentRuntime(
            settings=settings,
            approval_handler=approve_tool_call,
            audit_storage=audit_storage,
            secret_manager=secret_manager,
            redactor=redactor,
        )
    except Exception as exc:
        if audit_storage is not None:
            audit_storage.close()
        shutdown_logging()
        console.print(f"[red]Initialization failed: {approval_redactor.redact_text(str(exc))}[/red]")
        return

    model_info = runtime.get_model_info()
    console.print("[green]●[/green] Agent Runtime initialized")
    console.print("[green]●[/green] Model Gateway initialized")
    console.print(
        f"[dim]Adapter: {model_info.get('adapter', model_info['provider'])} | "
        f"Model: {model_info['model']}[/dim]"
    )
    console.print("\n[bold]Aether is ready.[/bold]")
    console.print(
        "[dim]/model 查看模型 | /tasks 查看任务 | /exit 退出[/dim]\n"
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
                report = runtime.model.get_capabilities()
                capability_lines = []
                for name, details in report["capabilities"].items():
                    capability_lines.append(
                        f"{name}: [bold]{details['status']}[/bold] "
                        f"(protocol={details['protocol']}, "
                        f"model={details['model']}, source={details['source']})"
                    )
                console.print(
                    Panel(
                        f"Adapter: [cyan]{info.get('adapter', info['provider'])}[/cyan]\n"
                        f"Model: [green]{info['model']}[/green]\n\n"
                        "[bold]Capabilities[/bold]\n"
                        + "\n".join(capability_lines),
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
                    console.print(
                        f"{task.task_id[:8]} | "
                        f"{task.status.value} | {task.goal}"
                    )
                continue

            task = await runtime.create_task(user_input)
            console.print(f"[dim]Task ID: {task.task_id}[/dim]")
            console.print("\n[bold green]Aether >[/bold green] ", end="")

            try:
                async for text in runtime.run_task_stream(task.task_id):
                    console.print(
                        text,
                        end="",
                        markup=False,
                        highlight=False,
                    )
                console.print("\n")
            except Exception as exc:
                safe_error = runtime.redactor.redact_text(str(exc))
                console.print(f"\n[red]Task failed: {safe_error}[/red]\n")
    finally:
        try:
            await runtime.close()
        finally:
            audit_storage.close()
            shutdown_logging()
            console.print("[dim]Aether stopped.[/dim]")


if __name__ == "__main__":
    asyncio.run(main())
