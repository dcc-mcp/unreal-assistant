"""Editor affinity and the public, in-process adapter contract."""

import os
import threading
from uuid import UUID

TITLE = "DCC Buddy"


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
