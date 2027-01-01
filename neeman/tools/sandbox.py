"""Tool sandbox capability discovery and environment confinement helpers.

Linux OS-level sandboxing is provided by Bubblewrap (``bwrap``) and Windows
uses a native AppContainer backend with Job Object containment. Both require an
explicit workspace and fail closed when unavailable. Process-isolated tools
always run with a scrubbed environment and a private temporary directory; that
is defense in depth, not an OS filesystem/network sandbox.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from typing import Any, Callable


SANDBOX_MAX_OUTPUT_BYTES = 1_048_576

# Only inert operating-system variables cross the process boundary. API keys,
# tokens, credentials and NEEMAN_* secrets are intentionally never forwarded.
SAFE_ENVIRONMENT_KEYS = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "OS",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "TZ",
    }
)


@dataclass(frozen=True)
class SandboxCapabilities:
    """Serializable description of the active sandbox boundary."""

    platform: str
    os_sandbox_backend: str
    os_sandbox_available: bool
    process_containment_backend: str
    process_containment_available: bool
    filesystem_isolation: bool
    network_isolation: bool
    environment_scrubbing: bool
    private_temp_dir: bool
    max_output_bytes: int
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "os_sandbox_backend": self.os_sandbox_backend,
            "os_sandbox_available": self.os_sandbox_available,
            "process_containment_backend": self.process_containment_backend,
            "process_containment_available": self.process_containment_available,
            "filesystem_isolation": self.filesystem_isolation,
            "network_isolation": self.network_isolation,
            "environment_scrubbing": self.environment_scrubbing,
            "private_temp_dir": self.private_temp_dir,
            "max_output_bytes": self.max_output_bytes,
            "reason": self.reason,
        }


class SandboxManager:
    """Detect and enforce tool sandbox prerequisites."""

    def capabilities(
        self,
        *,
        platform: str | None = None,
        which: Callable[[str], str | None] | None = None,
    ) -> SandboxCapabilities:
        current_platform = sys.platform if platform is None else platform
        lookup = shutil.which if which is None else which
        if current_platform.startswith("linux"):
            bwrap_path = lookup("bwrap")
            if bwrap_path:
                return SandboxCapabilities(
                    platform=current_platform,
                    os_sandbox_backend="bubblewrap",
                    os_sandbox_available=True,
                    process_containment_backend="posix_process_group",
                    process_containment_available=True,
                    filesystem_isolation=True,
                    network_isolation=True,
                    environment_scrubbing=True,
                    private_temp_dir=True,
                    max_output_bytes=SANDBOX_MAX_OUTPUT_BYTES,
                )
            return SandboxCapabilities(
                platform=current_platform,
                os_sandbox_backend="bubblewrap",
                os_sandbox_available=False,
                process_containment_backend="posix_process_group",
                process_containment_available=True,
                filesystem_isolation=False,
                network_isolation=False,
                environment_scrubbing=True,
                private_temp_dir=True,
                max_output_bytes=SANDBOX_MAX_OUTPUT_BYTES,
                reason="Bubblewrap (bwrap) is unavailable.",
            )
        if current_platform.startswith("win"):
            from neeman.tools.windows_sandbox import windows_appcontainer_support

            support = windows_appcontainer_support()
            return SandboxCapabilities(
                platform=current_platform,
                os_sandbox_backend="windows_appcontainer",
                os_sandbox_available=support.supported,
                process_containment_backend="windows_job_object",
                process_containment_available=True,
                filesystem_isolation=support.supported,
                network_isolation=support.supported,
                environment_scrubbing=True,
                private_temp_dir=True,
                max_output_bytes=SANDBOX_MAX_OUTPUT_BYTES,
                reason=(
                    None
                    if support.supported
                    else support.reason
                ),
            )
        return SandboxCapabilities(
            platform=current_platform,
            os_sandbox_backend="none",
            os_sandbox_available=False,
            process_containment_backend="posix_process_group",
            process_containment_available=True,
            filesystem_isolation=False,
            network_isolation=False,
            environment_scrubbing=True,
            private_temp_dir=True,
            max_output_bytes=SANDBOX_MAX_OUTPUT_BYTES,
            reason="No OS filesystem/network sandbox backend is available.",
        )

    def require_os_sandbox(
        self,
        *,
        platform: str | None = None,
        which: Callable[[str], str | None] | None = None,
    ) -> SandboxCapabilities:
        current_platform = sys.platform if platform is None else platform
        if current_platform.startswith("linux"):
            capabilities = self.capabilities(platform=current_platform, which=which)
            if not capabilities.os_sandbox_available:
                raise PermissionError(
                    "Tool requires an OS sandbox, but Bubblewrap (bwrap) is "
                    "unavailable; execution blocked."
                )
            return capabilities
        if current_platform.startswith("win"):
            capabilities = self.capabilities(platform=current_platform, which=which)
            if not capabilities.os_sandbox_available:
                reason = capabilities.reason or "Windows AppContainer is unavailable."
                raise PermissionError(
                    "Tool requires an OS sandbox, but Windows AppContainer is "
                    f"unavailable ({reason}); execution blocked."
                )
            return capabilities
        raise PermissionError(
            "Tool requires an OS sandbox, but no supported OS sandbox backend "
            "is available on this platform; execution blocked."
        )

    def os_sandbox_label(self, tool: Any) -> str:
        if not getattr(tool, "requires_os_sandbox", False):
            return "not_configured"
        capabilities = self.capabilities()
        if capabilities.os_sandbox_available:
            return f"{capabilities.os_sandbox_backend}_available"
        return "required_but_unavailable"


def sanitize_environment(
    *,
    workspace_dir: str | None = None,
    temp_dir: str | None = None,
) -> dict[str, str]:
    """Build a minimal environment for an isolated tool worker.

    Only inert OS variables are copied. ``workspace_dir`` and ``temp_dir`` must
    be absolute paths when provided. HOME/TEMP points at the private temporary
    directory so tools do not observe the invoking user's home directory.
    """
    if workspace_dir is not None:
        if not isinstance(workspace_dir, str) or not os.path.isabs(workspace_dir):
            raise ValueError("workspace_dir must be an absolute path or None.")
    if temp_dir is not None:
        if not isinstance(temp_dir, str) or not os.path.isabs(temp_dir):
            raise ValueError("temp_dir must be an absolute path or None.")
    safe_env = {
        key: value
        for key, value in os.environ.items()
        if key in SAFE_ENVIRONMENT_KEYS
    }
    if temp_dir is not None:
        for key in ("TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE"):
            safe_env[key] = temp_dir
    if workspace_dir is not None:
        safe_env["NEEMAN_WORKSPACE_DIR"] = workspace_dir
    return safe_env


def create_private_temp_dir() -> str:
    """Create a private per-execution directory for an isolated worker."""
    path = tempfile.mkdtemp(prefix="neeman-sandbox-")
    try:
        os.chmod(path, 0o700)
    except OSError:
        shutil.rmtree(path, ignore_errors=True)
        raise
    return path


def cleanup_private_temp_dir(path: str | None) -> None:
    if not path:
        return
    shutil.rmtree(path, ignore_errors=True)
