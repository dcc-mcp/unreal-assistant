"""DCC Buddy entry points for Unreal Editor 5.5. Importing has no editor effects."""

from ._dock import close, show
from ._dock import shutdown as _shutdown
from ._editor import native_registration
from ._menu import register_menu, unregister_menu
from ._web import WEB_RELEASE, web_release

__version__ = "0.1.0"
__all__ = [
    "WEB_RELEASE",
    "close",
    "native_registration",
    "register_menu",
    "show",
    "unregister",
    "unregister_menu",
    "web_release",
]


def unregister():
    """Detach the Tools action and dispose the dock before unloading the plugin."""
    try:
        unregister_menu()
    finally:
        _shutdown()
