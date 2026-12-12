# DCC Buddy for Unreal Editor

For Unreal **4.18 on Win64**, use the [native editor companion](legacy/ue418/README.md) and the [external Python sidecar guide](docs/python-sidecar.md). The two desktop environment variables are consumed only by the native 4.18 editor plugin.

## Unreal Editor 5.5

DCC Buddy for Unreal Editor. The `unreal-assistant` 0.1.0 Python wheel adds
**Tools → DCC Buddy** and an AuroraView dock in **Unreal Editor 5.5**.
Importing `unreal_assistant` does not start an adapter, service or window.

## Requirements

- Unreal Editor 5.5 with the Python Editor Script Plugin and a Python 3.11+
  environment. This Python integration does not support UE 4.18, commandlets
  or packaged games.
- A compatible AuroraView editor plugin with the packaged dock, asset and
  call-handler APIs. The dock uses the native navigation and mailbox controls.
- An existing in-process `UnrealMcpServer` from the Unreal DCC-MCP adapter.
  The owning plugin supplies the server or a zero-argument getter for it.
- `dcc-assistant-host==0.1.0` (the wheel's sole Python dependency), the
  matching reviewed web ZIP and a local DCC Buddy service for live sessions.
  The service controls access. A running adapter alone cannot grant access.

The Unreal SDK, editor plugins, service and web files ship separately.

## Install

Use the distribution installer to stage both wheels and the web ZIP. To
prepare the Python part offline, place the two wheels in `wheelhouse/` and
run this with a matching Python interpreter in a clean staging directory.

```sh
python -m pip install --no-index --find-links ./wheelhouse --no-compile --target ./stage/python unreal-assistant==0.1.0
```

A typical installation has the following layout. The installer makes
`stage/python` importable by the editor and supplies the ZIP path at startup.
Keep the ZIP intact.

```text
stage/
  python/
    dcc_assistant_host/
    unreal_assistant/
      resources/Content/Python/dcc_buddy_unreal.py
  unreal/
    dcc-assistant-web-0.1.0.zip
```

The optional plugin hook is wheel package data. The installer can copy
`unreal_assistant/resources/Content/Python/dcc_buddy_unreal.py` to the owning
plugin's `Content/Python/`. Its `startup(archive, get_server, release=None)`
and `shutdown()` functions delegate to the package. Call them from the plugin
lifecycle. The hook leaves an existing `init_unreal.py` intact.

## Use from the owning plugin

Run these entry points on the editor main thread. Register after
`LevelEditor.MainMenu.Tools` is available. The getter should read only the
current editor's server and return `None` while it is unavailable.

```python
from pathlib import Path

import unreal_assistant
from dcc_assistant_host.bundle import PIN


def on_editor_ready(install_root, get_server):
    archive = Path(install_root) / "unreal" / PIN.filename
    unreal_assistant.register_menu(archive, get_server)


def on_plugin_shutdown():
    unreal_assistant.unregister()
```

Choose **Tools → DCC Buddy** or call `unreal_assistant.show(archive, server)`
directly. Pass the live server object, not a URL, a gateway row or a shortened
ID. Both `show(archive, server, release=None)` and
`register_menu(archive, get_server, release=None)` default to the shared
`bundle.PIN`. A caller-supplied reviewed release keeps the 8 MiB budget.
The larger DCC Buddy motion bundle requires the installed SDK's actual pin,
its exact approved byte count and SHA-256, and the complete unpacked file map.
An older SDK rejects it. Both routes check `host.js` and the packaged CSS.
The shared SDK's `docs/motion-candidate.md` describes the isolated offline
build. Use `motion-candidate.lock.json` in that SDK to identify the exact
Web source revision, ZIP length, SHA-256 and file inventory. The local kit
uses Desktop mode and does not include a standalone service. Keep the SDK,
dock and Web ZIP from the same checked kit together. The legacy SDK pin
remains available. A matching filename or build label cannot authorize a ZIP.

Repeated registration updates the existing action. Opening the same release
for the same active server reuses its dock. The bridge binds the current
process and the adapter's complete nonzero UUID. A stopped or replaced
registration invalidates requests. Reopen the dock after restarting the
adapter. Older AuroraView message envelopes limit image attachments to 32 KiB.

## Unload and uninstall

1. Call `unreal_assistant.unregister()` (or the hook's `shutdown()`) before
   unloading AuroraView, the adapter or Python. This removes the menu and
   tick callback, closes the dock and requests session cleanup. Repeated
   calls are safe. Use `close()` for the dock alone or `unregister_menu()`
   for the action alone.
2. Remove the startup call and use the installer to remove the staged hook,
   wheel and archive. Keep shared dependencies that other hosts still use.
   For a regular pip environment, run `python -m pip uninstall unreal-assistant`
   in that environment. A `--target` installation is managed by its installer.

## Build and test

Build with `python -m build --wheel` using the setuptools backend. The
offline tests need Python 3.11+, pip and setuptools 77.0.3 or newer.

```sh
python -B -I -m unittest discover -s tests/python -v
```

The tests simulate the editor and shared transport, build a wheel in a
temporary directory and install it without network access. Real Slate menu
registration, rendering and service authorization require separate editor
acceptance.
