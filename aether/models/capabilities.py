"""Protocol-level and model-declared capability reporting for Model Gateway.

A protocol's ability to express a feature is not proof that a particular
model deployment implements it. Unknown model capabilities remain unknown
until declared by configuration or validated by a successful request.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Mapping


class CapabilityState(str, Enum):
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


class CapabilityError(RuntimeError):
    """Raised when a requested model capability is unavailable or unverified."""

    def __init__(
        self,
        capability: str,
        adapter: str,
        model: str,
        reason: str,
    ) -> None:
        self.capability = capability
        self.adapter = adapter
        self.model = model
        self.reason = reason
        super().__init__(
            f"Model capability '{capability}' is unavailable for "
            f"adapter '{adapter}' and model '{model}': {reason}"
        )


# These describe what Aether's adapter implementation can express, not
# guarantees made about every model served by the endpoint.
PROTOCOL_CAPABILITIES: dict[str, dict[str, bool]] = {
    "openai_compatible": {
        "tool_calling": True,
        "streaming": True,
        "structured_output": True,
    },
    "anthropic": {
        "tool_calling": True,
        "streaming": True,
        "structured_output": False,
    },
}


@dataclass(frozen=True)
class CapabilityReport:
    adapter: str
    model: str
    protocol: Mapping[str, bool]
    model_overrides: Mapping[str, bool]
    strict: bool

    def as_dict(self) -> dict:
        capabilities = {}
        for name, protocol_supported in self.protocol.items():
            declared = self.model_overrides.get(name)
            if not protocol_supported or declared is False:
                state = CapabilityState.UNSUPPORTED
            elif declared is True:
                state = CapabilityState.SUPPORTED
            else:
                state = CapabilityState.UNKNOWN
            capabilities[name] = {
                "protocol": (
                    CapabilityState.SUPPORTED.value
                    if protocol_supported
                    else CapabilityState.UNSUPPORTED.value
                ),
                "model": (
                    CapabilityState.UNKNOWN.value
                    if declared is None
                    else (
                        CapabilityState.SUPPORTED.value
                        if declared
                        else CapabilityState.UNSUPPORTED.value
                    )
                ),
                "status": state.value,
            }
        return {
            "adapter": self.adapter,
            "model": self.model,
            "strict": self.strict,
            "capabilities": capabilities,
        }


def build_capability_report(
    adapter: str,
    model: str,
    overrides: Mapping[str, bool] | None = None,
    strict: bool = False,
) -> CapabilityReport:
    protocol = PROTOCOL_CAPABILITIES.get(adapter)
    if protocol is None:
        raise ValueError(f"Unknown model adapter: {adapter}")
    return CapabilityReport(
        adapter=adapter,
        model=model,
        protocol=dict(protocol),
        model_overrides=dict(overrides or {}),
        strict=strict,
    )


def require_capability(
    report: CapabilityReport,
    capability: str,
) -> None:
    if capability not in report.protocol:
        raise ValueError(f"Unknown model capability: {capability}")
    if not report.protocol[capability]:
        raise CapabilityError(
            capability,
            report.adapter,
            report.model,
            "the selected protocol adapter does not implement this feature",
        )
    declared = report.model_overrides.get(capability)
    if declared is False:
        raise CapabilityError(
            capability,
            report.adapter,
            report.model,
            "the configured model capability profile declares it unsupported",
        )
    if report.strict and declared is not True:
        raise CapabilityError(
            capability,
            report.adapter,
            report.model,
            "strict capability mode requires an explicit true declaration",
        )
