from datetime import datetime, timezone
from math import isfinite
from typing import Any

from neeman.tools.base import ToolDefinition, ToolResult
from neeman.tools.registry import ToolRegistry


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


def calculator_verifier(
    arguments: dict[str, Any], result: ToolResult
) -> bool | str:
    """Independently recompute a pure calculation without calling its handler."""
    a = arguments.get("a")
    b = arguments.get("b")
    operation = arguments.get("operation")
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in (a, b)):
        return "Calculator verifier received invalid numeric arguments."
    if any(isinstance(value, float) and not isfinite(value) for value in (a, b)):
        return "Calculator verifier received non-finite arguments."
    try:
        if operation == "add":
            expected = a + b
        elif operation == "subtract":
            expected = a - b
        elif operation == "multiply":
            expected = a * b
        elif operation == "divide":
            if b == 0:
                return "Calculator verifier cannot validate division by zero."
            expected = a / b
        else:
            return "Calculator verifier received an unsupported operation."
    except (ArithmeticError, OverflowError):
        return "Calculator verifier could not recompute the result."
    if isinstance(expected, float) and not isfinite(expected):
        return "Calculator verifier recomputed a non-finite result."
    if isinstance(result.output, bool) or type(result.output) is not type(expected):
        return "Calculator result type does not match the independently computed result."
    return expected == result.output


def current_time_verifier(
    _arguments: dict[str, Any], result: ToolResult
) -> bool | str:
    """Check timestamp structure, UTC normalization, and freshness."""
    if not isinstance(result.output, dict):
        return "Time result must be an object."
    try:
        local_time = datetime.fromisoformat(result.output["local_time"])
        utc_time = datetime.fromisoformat(result.output["utc_time"])
    except (KeyError, TypeError, ValueError):
        return "Time result contains invalid ISO-8601 timestamps."
    if local_time.utcoffset() is None or utc_time.utcoffset() is None:
        return "Time result timestamps must include timezone offsets."
    if utc_time.utcoffset().total_seconds() != 0:
        return "UTC timestamp must use a zero UTC offset."
    if abs((local_time.astimezone(timezone.utc) - utc_time).total_seconds()) > 2:
        return "Local and UTC timestamps do not represent the same instant."
    if not isinstance(result.output.get("timezone"), str) or not result.output["timezone"].strip():
        return "Time result must include a non-empty timezone label."
    now = datetime.now(timezone.utc)
    if abs((now - utc_time).total_seconds()) > 30:
        return "Time result is stale or outside the allowed clock-skew window."
    return True


def register_builtin_tools(registry: ToolRegistry) -> None:
    """将 Neeman 内置工具注册到指定注册表。"""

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
            postcondition_verifier=calculator_verifier,
            risk_level="low",
            side_effects=[],
            concurrency_safe=True,
            version="1.0.0",
            timeout_seconds=10.0,
            idempotent=True,
            declared_permission="allow",
            capabilities=["math.calculate", "arithmetic.evaluate"],
            tags=["math", "calculator"],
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
            postcondition_verifier=current_time_verifier,
            risk_level="low",
            side_effects=[],
            concurrency_safe=True,
            version="1.0.0",
            timeout_seconds=10.0,
            idempotent=True,
            declared_permission="allow",
            capabilities=["time.read", "clock.now"],
            tags=["time", "clock"],
        ),
    ]

    for tool in tools:
        registry.register(tool)