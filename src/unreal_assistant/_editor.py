"""Editor affinity and the public, in-process adapter contract."""

import json
import os
import threading
import time
from pathlib import Path
from uuid import UUID

TITLE = "DCC Buddy"

_NATIVE_REGISTRY_TTL = 0.2
_NATIVE_ALIVE_STATUSES = (None, "available", "busy")
_native_lock = threading.Lock()
_native_proxies = {}


def _canonical_uuid(value):
    if isinstance(value, UUID):
        value = str(value)
    if isinstance(value, str) and len(value) == 36:
        try:
            identity = UUID(value)
        except (TypeError, ValueError):
            return None
        if identity.int and str(identity) == value.lower():
            return str(identity)
    return None


def _registry_dir():
    registry_dir = os.environ.get("DCC_MCP_REGISTRY_DIR")
    if registry_dir:
        return registry_dir
    profile = os.environ.get("USERPROFILE") or os.environ.get("HOME")
    return str(Path(profile) / ".dcc-mcp" / "registry-live") if profile else None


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


def _matches_pid(row, pid):
    return any(
        type(row.get(field)) is int and row.get(field) == pid
        for field in ("pid", "host_pid", "dcc_pid")
    )


def _lookup_native_identity(pid, registry_dir):
    for row in _native_registry_rows(registry_dir):
        if row.get("dcc_type") != "unreal" or row.get("status") not in _NATIVE_ALIVE_STATUSES:
            continue
        if not _matches_pid(row, pid):
            continue
        identity = _canonical_uuid(row.get("instance_id"))
        if identity is not None:
            return identity
    return None


class _NativeRegistration:
    """Dynamic, cached identity proxy for a native DLO sidecar."""

    def __init__(self, pid, identity, registry_dir, checked_at):
        self.pid = pid
        self.host_pid = pid
        self.process_id = pid
        self.instance_id = identity
        self._registry_dir = registry_dir
        self._lock = threading.Lock()
        self._alive = True
        self._next_check = checked_at + _NATIVE_REGISTRY_TTL

    def refresh_alive(self, checked_at):
        with self._lock:
            if not self._alive:
                return False
            self._next_check = checked_at + _NATIVE_REGISTRY_TTL
            return True

    @property
    def is_running(self):
        if os.getpid() != self.pid:
            return False
        now = time.monotonic()
        with self._lock:
            if not self._alive:
                return False
            if now < self._next_check:
                return True
            current = _lookup_native_identity(self.pid, self._registry_dir)
            if current != self.instance_id:
                self._alive = False
                return False
            self._next_check = now + _NATIVE_REGISTRY_TTL
            return True


def native_registration(pid=None):
    """Return a reusable, live identity proxy when the C++ sidecar owns the server.

    UE 5's embedded Python server exposes ``get_server()``. Native DLO mode
    deliberately does not create that Python object, while the menu and dock
    still need the same verified process UUID. The gateway registry is the
    shared, credential-free identity observation for that mode.
    """
    pid = os.getpid() if pid is None else int(pid)
    registry_dir = _registry_dir()
    if not registry_dir:
        return None
    identity = _lookup_native_identity(pid, registry_dir)
    if identity is None:
        with _native_lock:
            _native_proxies.pop(pid, None)
        return None
    now = time.monotonic()
    with _native_lock:
        proxy = _native_proxies.get(pid)
        if (
            proxy is not None
            and proxy._registry_dir == registry_dir
            and proxy.instance_id == identity
            and proxy.refresh_alive(now)
        ):
            return proxy
        proxy = _NativeRegistration(pid, identity, registry_dir, now)
        _native_proxies[pid] = proxy
        return proxy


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
        return _canonical_uuid(value)
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        pass
    return None
