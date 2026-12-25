
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ToolCallStatus(str, Enum):
    """工具调用生命周期状态。"""

    PENDING = "pending"
    APPROVED = "approved"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REJECTED = "rejected"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


@dataclass
class ToolCall:
    """模型提出的一次工具调用请求。"""

    call_id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.call_id, str) or not self.call_id.strip():
            raise ValueError("Tool call ID cannot be empty.")

        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Tool name cannot be empty.")

        if not isinstance(self.arguments, dict):
            raise TypeError("Tool arguments must be a dictionary.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "name": self.name,
            "arguments": self.arguments,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ToolCall":
        if not isinstance(data, dict):
            raise TypeError("Tool call data must be a dictionary.")

        return cls(
            call_id=data["call_id"],
            name=data["name"],
            arguments=data.get("arguments", {}),
        )


@dataclass
class ToolCallResult:
    """一次工具调用的标准化执行结果。"""

    call_id: str
    name: str
    status: ToolCallStatus
    output: Any = None
    error: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.call_id, str) or not self.call_id.strip():
            raise ValueError("Tool call ID cannot be empty.")

        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Tool name cannot be empty.")

        if not isinstance(self.status, ToolCallStatus):
            try:
                self.status = ToolCallStatus(self.status)
            except (ValueError, TypeError) as exc:
                raise ValueError(
                    f"Invalid tool call status: {self.status}"
                ) from exc

        if self.error is not None and not isinstance(self.error, str):
            raise TypeError("Tool error must be a string or None.")

        if self.status == ToolCallStatus.SUCCEEDED and self.error is not None:
            raise ValueError("A successful tool call cannot contain an error.")

        if self.status in {
            ToolCallStatus.FAILED,
            ToolCallStatus.REJECTED,
            ToolCallStatus.TIMED_OUT,
            ToolCallStatus.CANCELLED,
        } and not self.error:
            raise ValueError(
                "A failed, rejected, timed out, or cancelled tool call "
                "must contain an error message."
            )

    @property
    def success(self) -> bool:
        return self.status == ToolCallStatus.SUCCEEDED

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "name": self.name,
            "status": self.status.value,
            "success": self.success,
            "output": self.output,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ToolCallResult":
        if not isinstance(data, dict):
            raise TypeError("Tool call result data must be a dictionary.")

        return cls(
            call_id=data["call_id"],
            name=data["name"],
            status=ToolCallStatus(data["status"]),
            output=data.get("output"),
            error=data.get("error"),
        )


@dataclass
class AssistantTurn:
    """模型一轮响应，可能包含文本、工具调用或两者。"""

    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = "stop"

    def __post_init__(self) -> None:
        if self.content is not None and not isinstance(self.content, str):
            raise TypeError("Assistant content must be a string or None.")

        if not isinstance(self.tool_calls, list):
            raise TypeError("Tool calls must be a list.")

        if not all(isinstance(call, ToolCall) for call in self.tool_calls):
            raise TypeError("Every tool call must be a ToolCall instance.")

        if not isinstance(self.finish_reason, str) or not self.finish_reason:
            raise ValueError("Finish reason cannot be empty.")

    @property
    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)

    def to_dict(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "tool_calls": [
                call.to_dict() for call in self.tool_calls
            ],
            "finish_reason": self.finish_reason,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AssistantTurn":
        if not isinstance(data, dict):
            raise TypeError("Assistant turn data must be a dictionary.")

        return cls(
            content=data.get("content"),
            tool_calls=[
                ToolCall.from_dict(item)
                for item in data.get("tool_calls", [])
            ],
            finish_reason=data.get("finish_reason", "stop"),
        )
