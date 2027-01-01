import asyncio
import io
from types import SimpleNamespace

import pytest
from rich.console import Console

import main as main_module
from neeman.applications import cli, rich_cli
from neeman.core.task import TaskStatus
from neeman.logging.redactor import SecretRedactor


def _console():
    buffer = io.StringIO()
    console = Console(
        file=buffer,
        width=120,
        force_terminal=False,
        color_system=None,
        legacy_windows=False,
    )
    return console, buffer


class _Inputs:
    def __init__(self, values):
        self._iterator = iter(values)

    def __call__(self, prompt: str) -> str:
        return next(self._iterator)


class FakeRichRuntime:
    def __init__(self) -> None:
        self.redactor = SecretRedactor()
        self.planning_engine = object()
        self.calls: list[tuple] = []
        self.tasks = SimpleNamespace(get=lambda task_id: None)
        self._plan_task = SimpleNamespace(
            task_id="T1",
            goal="demo",
            plan=None,
            plan_approval={},
        )

    def get_model_info(self) -> dict:
        return {"protocol": "openai-compatible", "model": "fake-model"}

    async def create_task(self, goal: str):
        self.calls.append(("create", goal))
        return SimpleNamespace(task_id="T9", goal=goal)

    def list_tasks(self):
        self.calls.append(("list",))
        return []

    def load_task(self, task_id: str):
        self.calls.append(("load", task_id))
        return self._plan_task

    def revise_plan_step(self, task_id: str, step_id: str, description: str):
        self.calls.append(("revise", task_id, step_id, description))
        return SimpleNamespace(
            task_id=task_id,
            plan=SimpleNamespace(revision=2),
        )

    def approve_plan(self, task_id: str):
        self.calls.append(("approve", task_id))
        return SimpleNamespace(
            task_id=task_id,
            plan=SimpleNamespace(revision=2),
        )

    def reject_plan(self, task_id: str, reason=None):
        self.calls.append(("reject", task_id, reason))
        return SimpleNamespace(task_id=task_id)

    def resolve_interrupted_step(
        self,
        task_id: str,
        step_id: str,
        *,
        completed: bool,
        result=None,
    ):
        self.calls.append(
            ("resolve", task_id, step_id, completed, result)
        )

    async def run_task_stream(self, task_id: str):
        self.calls.append(("stream", task_id))
        yield "final output"

    def get_task(self, task_id: str):
        return SimpleNamespace(
            task_id=task_id,
            status=TaskStatus.COMPLETED,
            plan=None,
            goal="demo",
        )

    def _plan_approval_prompt(self, task) -> str:
        return "PROMPT"


def test_no_args_routes_to_rich_home(monkeypatch):
    seen: dict = {}
    sentinel_service = object()

    def fake_run_home_entry(*, service=None, **kwargs):
        seen["service"] = service
        return 0

    monkeypatch.setattr(rich_cli, "run_home_entry", fake_run_home_entry)

    assert cli.main([], service=sentinel_service) == 0
    assert seen["service"] is sentinel_service


def test_main_shim_forwards_cli_and_exports(monkeypatch):
    monkeypatch.setattr(
        "neeman.applications.cli.main",
        lambda *args, **kwargs: 7,
    )
    assert main_module.cli() == 7

    for name in (
        "console",
        "approval_redactor",
        "approve_tool_call",
        "show_banner",
        "show_welcome_screen",
        "quick_commands_markup",
        "welcome_panel",
        "NEEMAN_VERSION",
    ):
        assert hasattr(main_module, name)

    async def fake_main_async(service=None, **kwargs):
        return 42

    monkeypatch.setattr(main_module._rich_cli, "main_async", fake_main_async)
    assert asyncio.run(main_module.main()) == 42


@pytest.mark.parametrize("argv", [["--help"], ["--version"]])
def test_help_and_version_do_not_create_service(argv, monkeypatch, capsys):
    called: list[dict] = []

    def fail_create(*args, **kwargs):
        called.append(kwargs)
        raise AssertionError("ApplicationService.create should not be called")

    monkeypatch.setattr(
        cli.ApplicationService,
        "create",
        staticmethod(fail_create),
    )

    with pytest.raises(SystemExit) as exc_info:
        cli.main(argv)

    assert exc_info.value.code == 0
    assert called == []


def test_create_rich_service_enables_logging_and_approval_handler(monkeypatch):
    captured: dict = {}
    sentinel = object()

    def fake_create(**kwargs):
        captured.update(kwargs)
        return sentinel

    monkeypatch.setattr(
        rich_cli.ApplicationService,
        "create",
        staticmethod(fake_create),
    )

    assert rich_cli.create_rich_service() is sentinel
    assert captured["configure_logging"] is True
    assert captured["approval_context_handler"] is rich_cli.approve_tool_call


def test_rich_entry_creates_and_closes_owned_service(monkeypatch):
    class FakeService:
        def __init__(self) -> None:
            self.closed = 0

        async def close(self) -> None:
            self.closed += 1

    service = FakeService()
    console, buffer = _console()
    monkeypatch.setattr(
        rich_cli, "create_rich_service", lambda: service
    )

    async def fake_run_rich_home(service, *, console=None, input_fn=None):
        assert service is not None
        return 0

    monkeypatch.setattr(rich_cli, "run_rich_home", fake_run_rich_home)

    assert rich_cli.run_home_entry(console=console) == 0
    assert service.closed == 1
    assert "Neeman stopped." in buffer.getvalue()


def test_rich_entry_does_not_close_injected_service(monkeypatch):
    class FakeService:
        def __init__(self) -> None:
            self.closed = 0

        async def close(self) -> None:
            self.closed += 1

    service = FakeService()
    console, buffer = _console()

    async def fake_run_rich_home(service, *, console=None, input_fn=None):
        return 0

    monkeypatch.setattr(rich_cli, "run_rich_home", fake_run_rich_home)

    assert rich_cli.run_home_entry(service=service, console=console) == 0
    assert service.closed == 0
    assert "Neeman stopped." not in buffer.getvalue()


def test_rich_slash_commands_remain_compatible():
    runtime = FakeRichRuntime()
    service = SimpleNamespace(runtime=runtime, redactor=runtime.redactor)
    console, buffer = _console()
    inputs = _Inputs(
        [
            "/model",
            "/tasks",
            "/plan T1",
            "/revise T1 step_1 新描述",
            "/approve T1",
            "/reject T1 不需要",
            "/resolve T1 step_1 completed 已处理",
            "/resume T1",
            "/exit",
        ]
    )

    assert (
        asyncio.run(
            rich_cli.run_rich_home(
                service,
                console=console,
                input_fn=inputs,
            )
        )
        == 0
    )
    output = buffer.getvalue()
    assert "Current Model" in output
    assert "openai-compatible" in output
    assert "暂无任务" in output
    assert "该任务尚无执行计划" in output
    assert "计划已修改为 r2" in output
    assert "已批准计划 r2" in output
    assert "计划已拒绝，任务 T1 已取消" in output
    assert "中断步骤状态已更新" in output
    assert "Task ID: T1" in output
    assert "final output" in output
    assert ("revise", "T1", "step_1", "新描述") in runtime.calls
    assert ("approve", "T1") in runtime.calls
    assert ("reject", "T1", "不需要") in runtime.calls
    assert ("resolve", "T1", "step_1", True, "已处理") in runtime.calls
    assert ("stream", "T1") in runtime.calls
    assert rich_cli.approval_redactor is runtime.redactor


def test_rich_plan_approval_prompt_approves_and_streams():
    runtime = FakeRichRuntime()
    task = SimpleNamespace(
        task_id="T1",
        goal="demo",
        plan=SimpleNamespace(revision=1, steps=[]),
        plan_approval={},
    )
    console, buffer = _console()

    asyncio.run(
        rich_cli._prompt_plan_approval(
            runtime,
            task,
            console=console,
            input_fn=_Inputs([""]),
        )
    )

    assert ("approve", "T1") in runtime.calls
    assert ("stream", "T1") in runtime.calls
    assert "已批准，开始执行。" in buffer.getvalue()


def test_rich_plan_approval_prompt_rejects_with_reason():
    runtime = FakeRichRuntime()
    task = SimpleNamespace(
        task_id="T1",
        goal="demo",
        plan=SimpleNamespace(revision=1, steps=[]),
        plan_approval={},
    )
    console, buffer = _console()

    asyncio.run(
        rich_cli._prompt_plan_approval(
            runtime,
            task,
            console=console,
            input_fn=_Inputs(["n", "不需要"]),
        )
    )

    assert ("reject", "T1", "不需要") in runtime.calls
    assert "已取消该任务。" in buffer.getvalue()


def test_rich_tool_approval_redacts_arguments(monkeypatch):
    redactor = SecretRedactor()
    context = SimpleNamespace(
        call=SimpleNamespace(
            name="demo_tool",
            arguments={"password": "TOP_SECRET_PASSWORD"},
        ),
        side_effects=["No side effects"],
        risk_level="high",
        description="demo description",
        version="0.1.0",
        timeout_seconds=5,
        idempotent=True,
        declared_permission="require_approval",
        execution_boundary="process",
        os_sandbox="none",
    )
    console, buffer = _console()
    monkeypatch.setattr(rich_cli.Confirm, "ask", lambda *args, **kwargs: True)

    result = rich_cli.approve_tool_call(
        context,
        redactor=redactor,
        console=console,
    )

    assert result is True
    output = buffer.getvalue()
    assert "Tool execution approval required" in output
    assert "[REDACTED]" in output
    assert "TOP_SECRET_PASSWORD" not in output


@pytest.mark.parametrize(
    "args",
    [
        ["config", "show"],
        ["tasks", "list"],
        ["approvals", "list"],
        ["agents", "list"],
        ["audit", "list", "--kind", "applications"],
    ],
)
def test_management_commands_do_not_create_logs(tmp_path, args):
    out = io.StringIO()
    err = io.StringIO()

    code = cli.main(
        ["--root", str(tmp_path), *args],
        out=out,
        err=err,
    )

    assert code == 0, err.getvalue()
    assert not (tmp_path / "logs").exists()


def test_serve_under_root_uses_root_logs_and_closes_service(
    tmp_path, monkeypatch
):
    events: list[str] = []

    class FakeAPIServer:
        def __init__(self, service, *, host, port, token):
            self.service = service
            self.url = "http://127.0.0.1:0"
            self.token = "fake-token"
            self.web_url = "http://127.0.0.1:0/"

        def serve_forever(self):
            events.append("serve")

        def shutdown(self):
            events.append("shutdown")

    monkeypatch.setattr(cli, "ApplicationAPIServer", FakeAPIServer)
    monkeypatch.setattr(cli, "_command_needs_model", lambda args: False)
    real_create_service = cli._create_service

    def create_service_spy(args):
        service = real_create_service(args)
        events.append("service_created")
        original_close = service.close

        async def close_spy():
            events.append("service_close")
            await original_close()

        service.close = close_spy
        return service

    monkeypatch.setattr(cli, "_create_service", create_service_spy)

    out = io.StringIO()
    err = io.StringIO()
    code = cli.main(
        ["--root", str(tmp_path), "serve"],
        out=out,
        err=err,
    )

    assert code == 0, err.getvalue()
    assert (tmp_path / "logs").is_dir()
    assert events == [
        "service_created",
        "serve",
        "shutdown",
        "service_close",
    ]


class _FakeCloseableService:
    def __init__(self) -> None:
        self.closed = 0

    async def close(self) -> None:
        self.closed += 1


def test_web_closes_owned_service(tmp_path, monkeypatch):
    service = _FakeCloseableService()
    events: list[str] = []

    class FakeAPIServer:
        def __init__(self, service, *, host, port, token):
            self.web_url = "http://127.0.0.1:0/"

        def start_background(self):
            events.append("start")

        def shutdown(self):
            events.append("shutdown")

    def fake_sleep(_seconds):
        raise KeyboardInterrupt()

    monkeypatch.setattr(cli, "_create_service", lambda args: service)
    monkeypatch.setattr(cli, "ApplicationAPIServer", FakeAPIServer)
    monkeypatch.setattr(cli, "time", SimpleNamespace(sleep=fake_sleep))
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: True)

    code = cli.main(
        ["--root", str(tmp_path), "web"],
        out=io.StringIO(),
        err=io.StringIO(),
    )

    assert code == 0
    assert service.closed == 1
    assert events == ["start", "shutdown"]


def test_desktop_closes_desktop_and_owned_service(tmp_path, monkeypatch):
    service = _FakeCloseableService()
    events: list[str] = []

    class FakeDesktop:
        def __init__(self, service, *, host, port, token):
            self.url = "http://127.0.0.1:0/"
            self.native_window_ran = True

        def launch(self, *, open_browser, native_window, block):
            events.append("launch")

        def close(self):
            events.append("desktop_close")

    monkeypatch.setattr(cli, "_create_service", lambda args: service)
    monkeypatch.setattr(cli, "DesktopApplication", FakeDesktop)

    code = cli.main(
        [
            "--root",
            str(tmp_path),
            "desktop",
            "--no-browser",
            "--no-native",
        ],
        out=io.StringIO(),
        err=io.StringIO(),
    )

    assert code == 0
    assert service.closed == 1
    assert events == ["launch", "desktop_close"]
