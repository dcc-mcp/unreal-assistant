"""One editor-owned Tools action. Resolve the adapter only when needed."""

import os
from collections.abc import Callable
from typing import NamedTuple

from ._dock import show
from ._editor import TITLE, instance_id, native_registration, require_editor_thread

_MENU = "LevelEditor.MainMenu.Tools"
_OWNER = "DccBuddy.UnrealAssistant"
_ENTRY = "DccBuddy.OpenUnrealAssistant"
_entry_class = None
_registration = None


class _Registration(NamedTuple):
    menus: object
    entry: object
    archive: object
    get_server: Callable
    release: object

    def current_server(self):
        try:
            server = self.get_server()
            if server is None:
                server = native_registration()
            if instance_id(server, os.getpid()) is not None:
                return server
        except Exception:
            # The adapter may be unavailable while the editor is unloading it.
            pass
        return None


def _action_class(unreal):
    global _entry_class
    if _entry_class is None:

        @unreal.uclass()
        class DccBuddyMenuEntry(unreal.ToolMenuEntryScript):
            @unreal.ufunction(override=True)
            def can_execute(self, context):
                require_editor_thread()
                action = _registration
                return (
                    action is not None
                    and action.entry == self
                    and action.current_server() is not None
                )

            @unreal.ufunction(override=True)
            def execute(self, context):
                require_editor_thread()
                action = _registration
                if action is not None and action.entry == self:
                    server = action.current_server()
                    if server is not None:
                        show(action.archive, server, action.release)

        _entry_class = DccBuddyMenuEntry
    return _entry_class


def register_menu(archive, get_server, release=None):
    """Register once after the Level Editor loads. Repeated calls update the inputs."""
    global _registration
    require_editor_thread()
    if not callable(get_server):
        raise TypeError("get_server must return the current in-process Unreal adapter")
    if _registration is not None:
        _registration = _registration._replace(
            archive=archive, get_server=get_server, release=release
        )
        return

    import unreal

    menus = unreal.ToolMenus.get()
    if menus is None or menus.find_menu(_MENU) is None:
        raise RuntimeError("The Unreal Level Editor Tools menu is not available")
    entry = _action_class(unreal)()
    entry.init_entry(_OWNER, _MENU, _OWNER, _ENTRY, TITLE)
    _registration = _Registration(menus, entry, archive, get_server, release)
    try:
        if entry.register_menu_entry() is False:
            raise RuntimeError("Could not register the DCC Buddy menu")
        menus.refresh_all_widgets()
    except Exception:
        unregister_menu()
        raise


def unregister_menu():
    """Remove only the Tools action. The dock has its own lifetime."""
    global _registration
    require_editor_thread()
    if _registration is None:
        return
    menus = _registration.menus
    _registration = None
    menus.unregister_owner_by_name(_OWNER)
    menus.refresh_all_widgets()
