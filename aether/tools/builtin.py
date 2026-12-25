from datetime import datetime, timezone
from math import isfinite
from typing import Any

from aether.tools.base import ToolDefinition, ToolResult
from aether.tools.registry import ToolRegistry


def calculator_handler(arguments: dict[str, Any]) -> ToolResult:
    """执行基础数学运算。"""

    a = arguments["a"]
    b = arguments["b"]
    operation = arguments["operation"]

    # bool 是 int 的子类，因此需要单独排除。
    for name, value in (("a", a), ("b", b)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return ToolResult(
                success=False,
                error=f"Argument '{name}' must be a number.",
            )

        if isinstance(value, float) and not isfinite(value):
            return ToolResult(
                success=False,
                error=f"Argument '{name}' must be finite.",
            )

    if operation == "add":
        result = a + b
    elif operation == "subtract":
        result = a - b
    elif operation == "multiply":
        result = a * b
    elif operation == "divide":
        if b == 0:
            return ToolResult(
                success=False,
                error="Cannot divide by zero.",
            )
        result = a / b
    else:
        return ToolResult(
            success=False,
            error=f"Unsupported operation: {operation}",
        )

    if isinstance(result, float) and not isfinite(result):
        return ToolResult(
            success=False,
            error="Calculation result is not finite.",
        )

    return ToolResult(
        success=True,
        output=result,
    )


def get_current_time_handler(
    arguments: dict[str, Any],
) -> ToolResult:
    """获取当前系统本地时间和 UTC 时间。"""

    local_now = datetime.now().astimezone()
    utc_now = datetime.now(timezone.utc)

    return ToolResult(
        success=True,
        output={
            "local_time": local_now.isoformat(),
            "utc_time": utc_now.isoformat(),
            "timezone": str(local_now.tzinfo),
        },
    )


def register_builtin_tools(registry: ToolRegistry) -> None:
    """将 Aether 内置工具注册到指定注册表。"""

    tools = [
        ToolDefinition(
            name="calculator",
            description="执行基础数学计算，支持加减乘除。",
            parameters={
                "type": "object",
                "properties": {
                    "a": {
                        "type": "number",
                        "description": "第一个数字",
                    },
                    "b": {
                        "type": "number",
                        "description": "第二个数字",
                    },
                    "operation": {
                        "type": "string",
                        "enum": [
                            "add",
                            "subtract",
                            "multiply",
                            "divide",
                        ],
                        "description": "计算操作",
                    },
                },
                "required": ["a", "b", "operation"],
                "additionalProperties": False,
            },
            handler=calculator_handler,
        ),
        ToolDefinition(
            name="get_current_time",
            description="获取当前系统本地时间以及 UTC 时间。",
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
            handler=get_current_time_handler,
        ),
    ]

    for tool in tools:
        registry.register(tool)