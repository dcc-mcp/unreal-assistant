"""Own a single packaged AuroraView dock on the Unreal Editor thread."""

import json
import os
import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from weakref import ref

from ._assets import dock_assets, trusted_fragment, verified_assets
from ._editor import TITLE, instance_id, require_editor_thread
from ._web import dock_release

_VIEW = "DccBuddyUnreal"
_METHODS = ("assistant.ready", "assistant.submit", "assistant.collect")
_CONSISTENCY_INTERVAL = 0.2
_handler_class = None
_dock = None


class _FencedDocument:
    # AuroraView owns navigation and the mailbox generation for this document.
    current_url = ""
    is_loading = False


@dataclass
class _Dock:
    handler: object
    bridge: object
    library: object
    server: object
    pid: int
    identity: str
    archive: Path
    release: object
    cleanup: ExitStack = field(default_factory=ExitStack)
    next_consistency: float = field(default=float("-inf"), repr=False)

    def is_current(self):
        return instance_id(self.server, self.pid) == self.identity


def _callback_class(unreal):
    global _handler_class
    if _handler_class is None:

        @unreal.uclass()
        class DccBuddyDockHandler(unreal.AuroraViewDockCallHandler):
            @unreal.ufunction(override=True)
            def handle_dock_call(self, method, params_json):
                require_editor_thread()
                dock = _dock
                if dock is None or dock.handler != self or not dock.is_current():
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
                except Exception:
                    return '{"error":"DCC Buddy request failed"}'

        _handler_class = DccBuddyDockHandler
    return _handler_class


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

    class SmallMessageSession(DesktopSession):
        def call(self, intent):
            result = super().call(intent)
            if intent["type"] == "read" and result.get("composer"):
                # Older AuroraView builds reserve a 64 KiB envelope.
                composer = result["composer"]
                composer["imageBytes"] = min(composer.get("imageBytes", 32768), 32768)
            return result

    message_limit = getattr(library, "get_packaged_dock_message_limit", lambda: 0)
    session = DesktopSession if message_limit() >= 2 * 1024 * 1024 else SmallMessageSession
    transport = session(identity, "unreal")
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
    global _dock
    require_editor_thread()
    pid = os.getpid()
    identity = instance_id(server, pid)
    if _dock is not None and not _dock.is_current():
        close()
    if identity is None:
        raise RuntimeError("DCC Buddy requires a running local Unreal adapter with a full UUID")

    import unreal

    archive = Path(archive)
    release = dock_release(archive, release)
    library = unreal.AuroraViewDockLibrary
    if _dock is not None:
        if (
            _dock.server is server
            and _dock.identity == identity
            and _dock.archive == archive
            and _dock.release == release
            and library.is_packaged_dock_open(_VIEW)
        ):
            return
        close()
    if library.is_packaged_dock_open(_VIEW):
        raise RuntimeError("Another plugin already owns the DCC Buddy dock")

    files, stylesheets = verified_assets(archive, release)
    assets = dock_assets(unreal, files)
    handler = _callback_class(unreal)()
    bridge = _make_bridge(library, server, pid, identity)
    dock = _Dock(handler, bridge, library, server, pid, identity, archive, release)
    dock.cleanup.callback(bridge.close)
    try:
        fragment = trusted_fragment(bridge, stylesheets)
        if not dock.is_current():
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
    global _dock
    require_editor_thread()
    dock, _dock = _dock, None
    if dock is not None:
        dock.cleanup.close()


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
    if not dock.is_current() or not dock.library.is_packaged_dock_open(_VIEW):
        close()
