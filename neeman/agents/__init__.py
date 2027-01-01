"""Multi-agent identity, isolation, communication, delegation and collaboration."""

from neeman.agents.collaboration import (
    AgentCollaboration,
    CollaborationAssignment,
    CollaborationResult,
    SharedTask,
    SharedTaskCoordinator,
    SharedTaskStatus,
)
from neeman.agents.communication import AgentCommunicationError, AgentMessageBus
from neeman.agents.delegation import (
    AgentDelegationError,
    DelegationRecord,
    SpecializedAgentExecutor,
    TaskDelegationManager,
)
from neeman.agents.isolation import AgentIsolationError, AgentIsolationPolicy
from neeman.agents.models import AgentExecutionResult, AgentMessage, AgentProfile
from neeman.agents.registry import AgentRegistry, AgentRegistryError

__all__ = [
    "AgentCollaboration",
    "AgentCommunicationError",
    "AgentDelegationError",
    "AgentExecutionResult",
    "AgentIsolationError",
    "AgentIsolationPolicy",
    "AgentMessage",
    "AgentMessageBus",
    "AgentProfile",
    "AgentRegistry",
    "AgentRegistryError",
    "CollaborationAssignment",
    "CollaborationResult",
    "DelegationRecord",
    "SharedTask",
    "SharedTaskCoordinator",
    "SharedTaskStatus",
    "SpecializedAgentExecutor",
    "TaskDelegationManager",
]
