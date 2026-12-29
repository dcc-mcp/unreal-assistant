"""Own a single packaged AuroraView dock on the Unreal Editor thread."""

import json
import os
import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from weakref import ref

from ._assets import dock_assets, trusted_fragment, verified_assets
from ._editor import TITLE, instance_id, require_editor_thread
from ._web import DEFERRED_RELEASES, resolve_dock_request

_VIEW = "DccBuddyUnreal"
_METHODS = ("assistant.ready", "assistant.submit", "assistant.collect")
_CONSISTENCY_INTERVAL = 0.2
_REFLECTION_BUDGET = 0.004
_MIB = 1024 * 1024
_handler_class = None
_dock = None
_opening = None
_worker = None


class _FencedDocument:
    # AuroraView owns navigation and the mailbox generation for this document.
    current_url = ""
    is_loading = False


@dataclass(frozen=True)
class _Target:
    server: object
    pid: int
    identity: str
    archive: Path
    release: object

    def is_current(self):
        return instance_id(self.server, self.pid) == self.identity

    def matches(self, other):
        return self.server is other.server and self == other


@dataclass
class _Dock:
    target: _Target
    handler: object
    bridge: object
    library: object
    cleanup: ExitStack = field(default_factory=ExitStack)
    next_consistency: float = field(default=float("-inf"), repr=False)


@dataclass
class _Opening:
    target: _Target
    verified: Future
    cleanup: ExitStack = field(default_factory=ExitStack)
    remaining: Iterator | None = None
    assets: list = field(default_factory=list)

    def advance(self, unreal):
        if not self.verified.done():
            return False
        if self.remaining is None:
            files, _ = self.verified.result()
            self.remaining = dock_assets(unreal, files)
        # A reflected property is indivisible. Yield between files so a cold
        # open does not convert the entire release in one Slate callback.
        deadline = time.perf_counter() + _REFLECTION_BUDGET
        for asset in self.remaining:
            self.assets.append(asset)
            if time.perf_counter() >= deadline:
                return False
        return True


def _callback_class(unreal):
    global _handler_class
    if _handler_class is None:

        @unreal.uclass()
        class DccBuddyDockHandler(unreal.AuroraViewDockCallHandler):
            @unreal.ufunction(override=True)
            def handle_dock_call(self, method, params_json):
                require_editor_thread()
                dock = _dock
                if dock is None or dock.handler != self or not dock.target.is_current():
                    return '{"error":"The DCC Buddy dock is closed"}'
                bridge = dock.bridge
                calls = {
                    "assistant.ready": bridge.ready,
                    "assistant.submit": bridge.submit,
                    "assistant.collect": bridge.collect,
                }
                try:
                    value = calls[method](**json.loads(params_json))
                    return json.dumps({"value": value}, ensure_ascii=False, allow_nan=False)
                except (KeyError, TypeError, ValueError, RecursionError):
                    return '{"error":"Invalid DCC Buddy request"}'
                except Exception:  # noqa: BLE001 - never forward native exception text to the web document
                    return '{"error":"DCC Buddy request failed"}'

        _handler_class = DccBuddyDockHandler
    return _handler_class


def _dock_snapshot(snapshot, limit):
    """Narrow the response before the SDK derives both UI and send permissions."""
    # The pinned Unreal 5.5 CEF document enforces frame-src 'none'. A hint
    # would select an unusable iframe and suppress the packaged conversation.
    snapshot.pop("workbench", None)
    composer = snapshot.get("composer")
    if not isinstance(composer, dict) or limit >= 18 * _MIB:
        return snapshot

    # A 2 MiB envelope fits one 1 MiB image after Base64 and JSON. Older
    # 64 KiB mailboxes also need room for text, metadata and the message.
    image = _MIB if limit >= 2 * _MIB else 32 * 1024
    total = image + 8 * 4096 if limit >= 2 * _MIB else image
    for key, ceiling in (
        ("imageBytes", image), ("maxAttachments", 8), ("maxImages", 1),
        ("totalAttachmentBytes", total),
    ):
        if key in composer:
            value = composer[key]
            composer[key] = min(value, ceiling) if type(value) is int and value > 0 else 0
    return snapshot


def _make_bridge(library, server, pid, identity):
    from dcc_assistant_host.context import SourceContext
    from dcc_assistant_host.desktop import DesktopSession
    from dcc_assistant_host.web_bridge import WebBridge

    def read_context():
        current = instance_id(server, pid)
        return SourceContext(
            instance_id=current if current == identity else None,
            source="unreal-panel",
            dcc="unreal",
        )

    # Resolve the native API once on the editor thread. Never call it from
    # the SDK's transport worker, including during a progress refresh.
    limit = getattr(library, "get_packaged_dock_message_limit", lambda: 0)()
    if type(limit) is not int:
        limit = 0

    class DockSession(DesktopSession):
        # WebBridge serializes transport calls on one worker per dock. Bound
        # the whole read below its 65 s collection window, including startup.
        _read_until = None

        def call(self, intent):
            if intent["type"] != "read":
                return super().call(intent)
            self._read_until = time.monotonic() + 62
            try:
                return super().call(intent)
            finally:
                self._read_until = None

        def _post(self, operation, payload, timeout=10):
            if operation == "workbenchInput":
                raise ValueError("The packaged Unreal dock has no workbench frame")
            if self._read_until is not None:
                remaining = self._read_until - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("The Unreal panel read expired")
                timeout = min(timeout, remaining)
            result = super()._post(operation, payload, timeout=timeout)
            if operation == "getSnapshot" and isinstance(result, dict):
                return _dock_snapshot(result, limit)
            return result

    session = DockSession(identity, "unreal")
    # The SDK detects optional workbench inputs by the transport's methods.
    # Expose only the packaged conversation lifecycle to the fenced document.
    transport = SimpleNamespace(
        call=session.call, close=session.close, cancel_startup=getattr(session, "cancel_startup", None)
    )
    try:
        return WebBridge(
            _FencedDocument(),
            "",
            identity,
            transport,
            read_context=read_context,
            host_surface="unreal",
        )
    except Exception:
        transport.close()
        raise


def show(archive, server, release=None):
    """Mount a reviewed ZIP for this editor's running UnrealMcpServer."""
    require_editor_thread()
    pid = os.getpid()
    identity = instance_id(server, pid)
    active = _dock or _opening
    if active is not None and not active.target.is_current():
        close()
    if identity is None:
        raise RuntimeError("DCC Buddy requires a running local Unreal adapter with a full UUID")

    import unreal

    archive = Path(archive)
    release = resolve_dock_request(archive, release)
    target = _Target(server, pid, identity, archive, release)
    library = unreal.AuroraViewDockLibrary
    if _opening is not None:
        if _opening.target.matches(target):
            return
        close()
    if _dock is not None:
        if _dock.target.matches(target) and library.is_packaged_dock_open(_VIEW):
            return
        close()
    if library.is_packaged_dock_open(_VIEW):
        raise RuntimeError("Another plugin already owns the DCC Buddy dock")

    if release in DEFERRED_RELEASES:
        _start_open(unreal, target)
        return
    files, stylesheets = verified_assets(archive, release)
    _mount(unreal, target, list(dock_assets(unreal, files)), stylesheets)


def _start_open(unreal, target):
    global _opening, _worker
    if _worker is None:
        _worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dcc-buddy-unreal-assets")
    # The worker never sees a UObject, server, session, or Slate callback.
    job = _worker.submit(verified_assets, target.archive, target.release)
    pending = _Opening(target, job)
    pending.cleanup.callback(job.cancel)
    _opening = pending
    try:
        tick = unreal.register_slate_post_tick_callback(partial(_advance_open, ref(pending)))
        if tick is None:
            raise RuntimeError("Unreal did not register the asset callback")
        pending.cleanup.callback(unreal.unregister_slate_post_tick_callback, tick)
        if _opening is not pending:
            pending.cleanup.close()
    except Exception:
        if _opening is pending:
            _opening = None
        pending.cleanup.close()
        raise


def _advance_open(pending_ref, _delta):
    global _opening
    require_editor_thread()
    pending = pending_ref()
    if pending is None or pending is not _opening:
        return
    import unreal

    try:
        if not pending.target.is_current():
            close()
            return
        if not pending.advance(unreal) or _opening is not pending:
            return
        _, stylesheets = pending.verified.result()
        pending.cleanup.close()
        if _opening is not pending:
            return
        _opening = None
        if _dock is None and pending.target.is_current():
            _mount(unreal, pending.target, pending.assets, stylesheets)
    except Exception:  # noqa: BLE001 - retire failed work at the native Slate callback boundary
        if _opening is pending:
            _opening = None
            pending.cleanup.close()
        unreal.log_error("DCC Buddy could not load the pinned Unreal panel. Check the SDK and web release.")


def _mount(unreal, target, assets, stylesheets):
    global _dock
    library = unreal.AuroraViewDockLibrary
    if library.is_packaged_dock_open(_VIEW):
        raise RuntimeError("Another plugin already owns the DCC Buddy dock")
    handler = _callback_class(unreal)()
    bridge = _make_bridge(library, target.server, target.pid, target.identity)
    dock = _Dock(target, handler, bridge, library)
    dock.cleanup.callback(bridge.close)
    try:
        fragment = trusted_fragment(bridge, stylesheets)
        if not target.is_current():
            raise RuntimeError("The Unreal adapter changed while loading DCC Buddy")
        # The native call can synchronously enter the reflected handler.
        _dock = dock
        dock.cleanup.callback(library.close_packaged_dock, _VIEW)
        library.open_packaged_dock(_VIEW, fragment, TITLE, assets, list(_METHODS), handler)
        # A successful UE Python bool + OutError call can return an empty string.
        if _dock is not dock or not library.is_packaged_dock_open(_VIEW):
            raise RuntimeError("AuroraView could not open the DCC Buddy dock")
        # A delayed Slate callback must not keep an unloaded UObject or session alive.
        tick = unreal.register_slate_post_tick_callback(partial(_retire_closed_dock, ref(dock)))
        if tick is None:
            raise RuntimeError("Unreal did not register the DCC Buddy dock callback")
        dock.cleanup.callback(unreal.unregister_slate_post_tick_callback, tick)
        if _dock is not dock:
            raise RuntimeError("The DCC Buddy dock closed during Slate registration")
    except Exception:
        if _dock is dock:
            _dock = None
        dock.cleanup.close()
        raise


def close():
    """Invalidate callbacks before releasing Slate, the native dock and the bridge."""
    global _dock, _opening
    require_editor_thread()
    pending, _opening = _opening, None
    dock, _dock = _dock, None
    if pending is not None:
        pending.cleanup.close()
    if dock is not None:
        dock.cleanup.close()


def shutdown():
    """Release the file worker without waiting for disk I/O on the editor thread."""
    global _worker
    require_editor_thread()
    worker, _worker = _worker, None
    try:
        close()
    finally:
        if worker is not None:
            worker.shutdown(wait=False, cancel_futures=True)


def _retire_closed_dock(dock_ref, _delta):
    dock = dock_ref()
    if dock is None or dock is not _dock:
        return
    # The expensive adapter and native dock checks are a background fallback,
    # not a user request. A fresh dock gets its own first immediate sample.
    now = time.monotonic()
    if now < dock.next_consistency:
        return
    require_editor_thread()
    dock.next_consistency = now + _CONSISTENCY_INTERVAL
    if not dock.target.is_current() or not dock.library.is_packaged_dock_open(_VIEW):
        close()
