"""NE'EMAN application layer: unified API, Web, Desktop and CLI surfaces."""

from .agent_management import AgentManagementService
from .api import ApplicationAPIServer
from .approvals import ToolApprovalBroker
from .configuration import ConfigurationManager
from .desktop import DesktopApplication
from .errors import (
    ApplicationError,
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PayloadTooLargeError,
    PermissionDeniedError,
    ValidationError,
)
from .service import ApplicationService
from .task_monitoring import TaskMonitoringService
from .web import app_css, app_js, index_html

__all__ = [
    "AgentManagementService",
    "ApplicationAPIServer",
    "ApplicationError",
    "ApplicationService",
    "AuthenticationError",
    "ConfigurationManager",
    "ConflictError",
    "DesktopApplication",
    "NotFoundError",
    "PayloadTooLargeError",
    "PermissionDeniedError",
    "TaskMonitoringService",
    "ToolApprovalBroker",
    "ValidationError",
    "app_css",
    "app_js",
    "index_html",
]
