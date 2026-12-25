from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable


@dataclass
class ToolResult:
    """统一的工具执行结果。"""

    success: bool
    output: Any = None
    error: str | None = None

    def to_dict(self) -> dict:
        return {
            "success": self.success,
            "output": self.output,
            "error": self.error,
        }


ToolHandler = Callable[
    [dict[str, Any]],
    ToolResult | Awaitable[ToolResult],
]


@dataclass
class ToolDefinition:
    """工具定义：描述工具能力、参数结构和执行入口。"""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler = field(repr=False)

    def __post_init__(self):
        if not self.name or not self.name.strip():
            raise ValueError("Tool name cannot be empty.")

        if not self.description or not self.description.strip():
            raise ValueError("Tool description cannot be empty.")

        if not callable(self.handler):
            raise TypeError("Tool handler must be callable.")

        if not isinstance(self.parameters, dict):
            raise TypeError("Tool parameters must be a dictionary.")
