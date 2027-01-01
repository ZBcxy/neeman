"""Desktop launcher sharing the same local service, API and web console."""

from __future__ import annotations

import threading
import webbrowser
from typing import Any, Callable

from .api import ApplicationAPIServer
from .service import ApplicationService


class DesktopApplication:
    """Local desktop entry point for NE'EMAN.

    The desktop application owns a local authenticated API server and opens
    the same web console used by the Web Application. Optional native Tkinter
    shell provides status controls; when Tk or a display is unavailable it
    falls back to the system browser without changing authorization semantics.
    """

    def __init__(
        self,
        service: ApplicationService,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        token: str | None = None,
        browser_opener: Callable[[str], Any] | None = None,
        native_window_factory: Callable[["DesktopApplication", str], bool] | None = None,
    ) -> None:
        if not isinstance(service, ApplicationService):
            raise TypeError("service must be an ApplicationService instance.")
        self.service = service
        self.server = ApplicationAPIServer(
            service,
            host=host,
            port=port,
            token=token,
        )
        self.browser_opener = browser_opener or webbrowser.open
        self._native_window_factory = native_window_factory
        self.opened_urls: list[str] = []
        self.native_window_ran = False
        self._stop_event = threading.Event()
        self._started = False
        self._closed = False

    @property
    def url(self) -> str:
        return self.server.url

    @property
    def web_url(self) -> str:
        return self.server.web_url

    def start(self) -> str:
        if self._closed:
            raise RuntimeError("Desktop application is already closed.")
        if not self._started:
            self.server.start_background()
            self._started = True
        return self.server.web_url

    def open_console(self, url: str | None = None) -> Any:
        target = url or self.server.web_url
        self.opened_urls.append(target)
        return self.browser_opener(target)

    def launch(
        self,
        *,
        open_browser: bool = True,
        block: bool = False,
        native_window: bool = False,
    ) -> str:
        url = self.start()
        if native_window:
            self.native_window_ran = bool(self._run_native_window(url))
            if self.native_window_ran:
                return url
        if open_browser:
            self.open_console(url)
        if block:
            self.wait()
        return url

    def _run_native_window(self, url: str) -> bool:
        if self._native_window_factory is not None:
            return bool(self._native_window_factory(self, url))
        try:
            import tkinter as tk
        except Exception:
            return False
        try:
            root = tk.Tk()
        except Exception:
            return False
        try:
            root.title("NE'EMAN Desktop")
            root.geometry("760x480")
            root.configure(bg="#0b1020")
            title = tk.Label(
                root,
                text="NE'EMAN",
                font=("Segoe UI", 24, "bold"),
                fg="#5eead4",
                bg="#0b1020",
            )
            title.pack(pady=(28, 6))
            subtitle = tk.Label(
                root,
                text="本地智能体运行时 · 统一控制台",
                font=("Segoe UI", 11),
                fg="#8fa3c2",
                bg="#0b1020",
            )
            subtitle.pack()
            status = tk.Label(
                root,
                text="正在加载状态…",
                font=("Consolas", 10),
                fg="#e6edf7",
                bg="#121a2e",
                padx=16,
                pady=14,
                justify="left",
            )
            status.pack(fill="x", padx=34, pady=20)

            def refresh_status() -> None:
                try:
                    overview = self.service.overview()
                    status.configure(text=(
                        f"模型：{overview['model'].get('model', '-')}\n"
                        f"任务：{overview['tasks']['total']} 个"
                        f" · 等待计划审批 {len(overview['tasks']['waiting_approval'])} 个\n"
                        f"工具审批待处理：{overview['approvals']['pending_tool_approvals']}\n"
                        f"Agent：{overview['agents']['enabled']} 启用 / {overview['agents']['total']} 总数"
                    ))
                except Exception as exc:
                    status.configure(text=f"状态刷新失败：{exc}")
                if not self._closed:
                    root.after(2000, refresh_status)

            def open_clicked() -> None:
                self.open_console(url)

            def exit_clicked() -> None:
                self.close()
                try:
                    root.destroy()
                except Exception:
                    pass

            buttons = tk.Frame(root, bg="#0b1020")
            buttons.pack(pady=8)
            open_button = tk.Button(
                buttons,
                text="打开 Web 控制台",
                command=open_clicked,
                bg="#5eead4",
                fg="#08111f",
                activebackground="#60a5fa",
                relief="flat",
                padx=18,
                pady=8,
            )
            open_button.pack(side="left", padx=8)
            exit_button = tk.Button(
                buttons,
                text="退出",
                command=exit_clicked,
                bg="#18233c",
                fg="#e6edf7",
                activebackground="#263553",
                relief="flat",
                padx=18,
                pady=8,
            )
            exit_button.pack(side="left", padx=8)
            root.protocol("WM_DELETE_WINDOW", exit_clicked)
            refresh_status()
            root.mainloop()
            return True
        except Exception:
            try:
                root.destroy()
            except Exception:
                pass
            return False

    def wait(self, timeout: float | None = None) -> None:
        self._stop_event.wait(timeout)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop_event.set()
        self.server.shutdown()

    def __enter__(self) -> "DesktopApplication":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
