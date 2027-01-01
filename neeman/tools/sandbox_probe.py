"""Serializable boundary probe used to verify the real Bubblewrap sandbox.

This module lives inside the installed package so the isolated worker can
import the handler after only the ``neeman`` package is mounted into the
sandbox.
"""

import os
import socket
import sys
import time

from neeman.tools.base import ToolResult


def active_hardware_addresses():
    """Return non-loopback interfaces with a non-zero hardware address."""
    import fcntl
    import struct

    addresses = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for _index, name in socket.if_nameindex():
            if name == "lo":
                continue
            try:
                raw = fcntl.ioctl(
                    sock.fileno(),
                    0x8927,
                    struct.pack("256s", name[:15].encode("utf-8")),
                )
            except OSError:
                continue
            mac = raw[18:24]
            if mac != b"\x00" * 6:
                addresses[name] = mac.hex()
    return addresses


def bubblewrap_boundary_probe(arguments):
    marker_path = arguments["host_marker"]
    try:
        with open(marker_path, "r", encoding="utf-8") as handle:
            host_marker_visible = handle.read() == "host-only-secret"
    except OSError:
        host_marker_visible = False

    workspace_file = arguments["workspace_file"]
    with open(workspace_file, "w", encoding="utf-8") as handle:
        handle.write("workspace-write-ok")

    network_namespace_inode = os.stat("/proc/self/ns/net").st_ino
    network_namespace_isolated = network_namespace_inode != arguments["host_netns_inode"]
    sandbox_interfaces = [name for _index, name in socket.if_nameindex()]
    sandbox_hardware = active_hardware_addresses()
    host_interfaces = set(arguments.get("host_interfaces", [])) - {"lo"}
    visible_host_interfaces = sorted(
        name for name in sandbox_hardware if name in host_interfaces
    )

    root_stats = os.statvfs("/")
    tmp_stats = os.statvfs("/var/tmp")
    return ToolResult(success=True, output={
        "host_marker_visible": host_marker_visible,
        "workspace_write_ok": True,
        "network_namespace_isolated": network_namespace_isolated,
        "sandbox_interfaces": sandbox_interfaces,
        "visible_host_interfaces": visible_host_interfaces,
        "root_capacity": root_stats.f_blocks * root_stats.f_frsize,
        "tmp_capacity": tmp_stats.f_blocks * tmp_stats.f_frsize,
    })


def bubblewrap_boundary_verifier(arguments, result):
    output = result.output
    if output["host_marker_visible"]:
        return "Host-only marker was visible inside the sandbox."
    if not output["workspace_write_ok"]:
        return "Sandbox workspace was not writable."
    if not output["network_namespace_isolated"]:
        return "Network namespace inode matches the host namespace."
    if output["visible_host_interfaces"]:
        return "Host network interfaces are visible inside the sandbox."
    if output["root_capacity"] > arguments["root_limit"]:
        return "Sandbox root tmpfs exceeded its configured capacity."
    if output["tmp_capacity"] > arguments["tmp_limit"]:
        return "Sandbox /var/tmp exceeded its configured capacity."
    return True


def windows_appcontainer_boundary_probe(arguments):
    marker_path = arguments["host_marker"]
    host_write_path = arguments["host_write_path"]
    try:
        with open(marker_path, "r", encoding="utf-8") as handle:
            host_marker_visible = handle.read() == "host-only-secret"
    except OSError:
        host_marker_visible = False

    extra_host_path = arguments.get("extra_host_path")
    extra_host_visible = False
    if extra_host_path:
        try:
            with open(extra_host_path, "r", encoding="utf-8", errors="replace") as handle:
                extra_host_visible = bool(handle.read(64))
        except OSError:
            extra_host_visible = False

    workspace_file = arguments["workspace_file"]
    with open(workspace_file, "w", encoding="utf-8") as handle:
        handle.write("workspace-write-ok")
    with open(workspace_file, "r", encoding="utf-8") as handle:
        workspace_write_ok = handle.read() == "workspace-write-ok"

    try:
        with open(host_write_path, "w", encoding="utf-8") as handle:
            handle.write("host-write-should-fail")
        host_write_blocked = False
    except OSError:
        host_write_blocked = True

    temp_dir = os.environ.get("TEMP", "")
    temp_error = None
    try:
        temp_path = os.path.join(temp_dir, "sandbox-temp-proof.txt")
        with open(temp_path, "w", encoding="utf-8") as handle:
            handle.write("temp-write-ok")
        temp_write_ok = os.path.isfile(temp_path)
    except OSError as exc:
        temp_write_ok = False
        temp_error = f"{type(exc).__name__}: {exc}"

    network_error_code = None
    network_blocked = False
    target_host, target_port = arguments.get("network_target", ["1.1.1.1", 80])
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(2.0)
            sock.connect((target_host, int(target_port)))
    except OSError as exc:
        network_error_code = getattr(exc, "winerror", None) or exc.errno
        network_blocked = network_error_code in {10013, 10051, 11001, 10060, 10061, 10065}
    return ToolResult(
        success=True,
        output={
            "host_marker_visible": host_marker_visible,
            "extra_host_visible": extra_host_visible,
            "host_write_blocked": host_write_blocked,
            "workspace_write_ok": workspace_write_ok,
            "temp_write_ok": temp_write_ok,
            "temp_dir": temp_dir,
            "temp_error": temp_error,
            "network_blocked": network_blocked,
            "network_error_code": network_error_code,
            "cwd": os.getcwd(),
            "workspace_env": os.environ.get("NEEMAN_WORKSPACE_DIR"),
            "env_keys": sorted(os.environ),
        },
    )


def windows_appcontainer_boundary_verifier(arguments, result):
    output = result.output
    if output["host_marker_visible"]:
        return "Host-only marker was visible inside the AppContainer."
    if output.get("extra_host_visible"):
        return "An arbitrary host file was readable inside the AppContainer."
    if not output["host_write_blocked"]:
        return "AppContainer wrote outside its sandbox workspace."
    if not output["workspace_write_ok"]:
        return "Sandbox workspace was not writable."
    if not output["temp_write_ok"]:
        return "Sandbox private temp directory was not writable."
    if not output["network_blocked"]:
        return "AppContainer network connection was not blocked."
    expected_workspace = arguments["expected_workspace"]
    if os.path.normcase(output["cwd"]) != os.path.normcase(expected_workspace):
        return "AppContainer worker working directory does not match the workspace."
    if os.path.normcase(
        str(output.get("workspace_env") or "")
    ) != os.path.normcase(expected_workspace):
        return "AppContainer worker workspace environment does not match the workspace."
    expected_secret_names = {
        name.upper() for name in arguments.get("forbidden_env_names", [])
    }
    visible_secret_names = sorted(
        key for key in output["env_keys"] if key.upper() in expected_secret_names
    )
    if visible_secret_names:
        return "Sandbox environment leaked secret keys: " + ", ".join(visible_secret_names)
    return True


def windows_timeout_probe(arguments):
    time.sleep(float(arguments.get("seconds", 30.0)))
    return ToolResult(success=True, output="unexpected-completion")


def windows_descendant_probe(arguments):
    import subprocess

    marker = arguments["marker"]
    started_marker = arguments["started_marker"]
    child_code = (
        "import sys,time; time.sleep(float(sys.argv[2])); "
        "open(sys.argv[1],'w').write('child-survived')"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", child_code, marker, str(arguments.get("delay_seconds", 2.0))],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    with open(started_marker, "w", encoding="utf-8") as handle:
        handle.write(str(child.pid))
    time.sleep(float(arguments.get("parent_seconds", 30.0)))
    return ToolResult(success=True, output=child.pid)
