"""UE 5.5 plugin hook. The owning plugin supplies its reviewed ZIP and server getter."""


def startup(archive, get_server, release=None):
    """Call on the editor thread once LevelEditor.MainMenu.Tools exists."""
    from unreal_assistant import register_menu

    register_menu(archive, get_server, release)


def shutdown():
    """Call before unloading AuroraView or shutting down the Python plugin."""
    from unreal_assistant import unregister

    unregister()
