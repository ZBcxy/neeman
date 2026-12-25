
import asyncio

from rich.console import Console
from rich.panel import Panel

from aether.core.runtime import AgentRuntime


console = Console()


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


async def main():

    show_banner()

    try:
        runtime = AgentRuntime()
    except Exception as exc:
        console.print(
            f"[red]Initialization failed: {exc}[/red]"
        )
        return

    model_info = runtime.get_model_info()

    console.print("[green]●[/green] Agent Runtime initialized")
    console.print("[green]●[/green] Model Gateway initialized")
    console.print(
        f"[dim]Provider: {model_info['provider']} | "
        f"Model: {model_info['model']}[/dim]"
    )

    console.print("\n[bold]Aether is ready.[/bold]")
    console.print(
        "[dim]/model 查看模型 | /tasks 查看任务 | "
        "/exit 退出[/dim]\n"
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
                    console.print(
                        f"{task.task_id[:8]} | "
                        f"{task.status.value} | {task.goal}"
                    )
                continue

            task = await runtime.create_task(user_input)

            console.print(
                f"[dim]Task ID: {task.task_id}[/dim]"
            )

            console.print(
                "\n[bold green]Aether >[/bold green] ",
                end="",
            )

            try:
                async for text in runtime.run_task_stream(
                    task.task_id
                ):
                    console.print(
                        text,
                        end="",
                        markup=False,
                        highlight=False,
                    )

                console.print("\n")

            except Exception as exc:
                console.print(
                    f"\n[red]Task failed: {exc}[/red]\n"
                )

    finally:
        await runtime.close()
        console.print("[dim]Aether stopped.[/dim]")


if __name__ == "__main__":
    asyncio.run(main())
