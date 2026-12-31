"""Editor affinity and the public, in-process adapter contract."""

import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

TITLE = "DCC Buddy"


def _native_registry_rows(registry_dir):
    """Read only the bounded gateway records needed for a native sidecar menu."""
    path = Path(registry_dir) / "services.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return ()
    if isinstance(raw, list):
        return tuple(item for item in raw if isinstance(item, dict))
    if isinstance(raw, dict):
        rows = raw.get("instances")
        if isinstance(rows, list):
            return tuple(item for item in rows if isinstance(item, dict))
    return ()


def native_registration(pid=None):
    """Return a minimal identity proxy when the C++ sidecar owns the server.

    UE 5's embedded Python server exposes ``get_server()``. Native DLO mode
    deliberately does not create that Python object, while the menu and dock
    still need the same verified process UUID. The gateway registry is the
    shared, credential-free identity observation for that mode.
    """
    pid = os.getpid() if pid is None else int(pid)
    registry_dir = os.environ.get("DCC_MCP_REGISTRY_DIR")
    if not registry_dir:
        profile = os.environ.get("USERPROFILE") or os.environ.get("HOME")
        registry_dir = str(Path(profile) / ".dcc-mcp" / "registry") if profile else None
    if not registry_dir:
        return None
    for row in _native_registry_rows(registry_dir):
        if row.get("dcc_type") != "unreal" or row.get("status") not in (None, "available"):
            continue
        if row.get("pid") != pid and row.get("host_pid") != pid and row.get("dcc_pid") != pid:
            continue
        value = row.get("instance_id")
        try:
            identity = str(UUID(str(value)))
        except (AttributeError, TypeError, ValueError):
            continue
        return SimpleNamespace(
            is_running=True,
            instance_id=identity,
            pid=pid,
            host_pid=pid,
            process_id=pid,
        )
    return None


def require_editor_thread():
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("DCC Buddy requires the Unreal Editor main thread")


def instance_id(server, pid):
    """Read only thread-safe registration data, including on the bridge worker."""
    try:
        if os.getpid() != pid or getattr(server, "is_running", False) is not True:
            return None
        # UnrealMcpServer itself has no PID field. Reject inconsistent metadata
        # from hosts that expose one in addition to their in-process server.
        for field in ("pid", "host_pid", "process_id"):
            if getattr(server, field, pid) != pid:
                return None
        value = server.instance_id
        if isinstance(value, UUID):
            value = str(value)
        if isinstance(value, str) and len(value) == 36:
            identity = UUID(value)
            if identity.int and str(identity) == value.lower():
                return str(identity)
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        pass
    return None
