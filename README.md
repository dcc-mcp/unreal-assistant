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
  For handoffs, use the SDK build with handoff v1 support and a matching
  broker. Verify the SDK wheel digest against your distribution's build record.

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
    dcc-assistant-web-0.1.11.zip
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


def on_editor_ready(install_root, get_server):
    archive = Path(install_root) / "unreal" / unreal_assistant.WEB_RELEASE.filename
    unreal_assistant.register_menu(archive, get_server)


def on_plugin_shutdown():
    unreal_assistant.unregister()
```

Choose **Tools → DCC Buddy** or call `unreal_assistant.show(archive, server)`
directly. Pass the live server object, not a URL, a gateway row or a shortened
ID. Both `show(archive, server, release=None)` and
`register_menu(archive, get_server, release=None)` select the exact reviewed
ZIP by filename. For large archives omit the release argument or pass the
installed SDK's own `bundle.PIN` object. Keep the original archive name.
A previous installation can pass its original 0.1.0 path directly.
Nothing is downloaded or selected
from another installation.

## Reviewed web releases

Both Unreal hosts read the same [release table](src/unreal_assistant/_web.py).
The web version is independent of the plugin and Python distribution versions.

| ZIP | SHA-256 |
| --- | --- |
| `dcc-assistant-web-0.1.11.zip` | `4ba4a5cc1c541926db4e7aa1d2cbd92a4133796758f3921d9fc2af4d03cb88e0` |
| `dcc-assistant-web-0.1.10.zip` | `c417708a7f2c1d30cb59cce274f2eb8d07c454e9d4ba8a3eb2eec379868fa241` |
| `dcc-assistant-web-0.1.9.zip` | `9c428e08c660a0ed0952e525ff530ca19ea87f9d583ca8ff61232651e645c6fe` |
| `dcc-assistant-web-0.1.8.zip` | `976abd481dcc66cc652efa49401c74e8172f28f460f4f34f392b7a000e924e30` |
| `dcc-assistant-web-0.1.7.zip` | `e0e6b2c33a9afd1be4de3e3f3cd2180939fb0ac97b01d63f7a593f7025c50d2c` |
| `dcc-assistant-web-0.1.6.zip` | `a2ac5e8b8977a4d7b725f7b0d23a842dea64330e5878e9e6d2276ee7c07ee3b1` |
| `dcc-assistant-web-0.1.5.zip` | `359c3cb7a74d47ee159374e0f22d1c0b0f08036abfe11e4f459546f80b050c6b` |
| `dcc-assistant-web-0.1.4.zip` | `8c592159d74a75b031f5ae426ba5d88dbab0b13b3945d411d580aaa486d3a937` |
| `dcc-assistant-web-0.1.3.zip` | `0be873bd9c1d5becd4339439bac81d52848948811716697ebc82cb3dd665c58f` |
| `dcc-assistant-web-0.1.1.zip` | `1bf9693a9fd971499b52313561ef4fd1358c7122b7d63d7e6197fe7e024b7a2f` |
| `dcc-assistant-web-0.1.0.zip` | `11b3018e1251218a355ab3ef6ded7e3ac9701762fc336c629fa2af58ee6892f2` |

The archive reader checks the size, digest, unique Windows-safe member names,
required legal files, local module entry and stylesheets. The dock serves
only `host.js` and `assets/` on the packaged origin. See the
[native build and offline checks](legacy/ue418/README.md#stage-and-build)
for the per-member report and the real ZIP / SDK test.

### Focused chat and the Desktop workbench

`WEB_RELEASE` selects the [0.1.11 review archive](https://github.com/dcc-mcp/dcc-assistant/actions/runs/52616934169)
from [PR #33](https://github.com/dcc-mcp/dcc-assistant/pull/33) at head
`ed455f5122b34e882160a9a89942da3c117eb083`. The verified merge commit is
`cc46d01750b7b80f6efe3b2d9a30de29dee1f5d4`. Check 19,909,893 bytes,
112 entries, 21,849,197 expanded bytes and 105 public assets. Do not
substitute a local rebuild with the same filename. Keep the installed SDK's
matching pin and rebuild the 4.18 DLL against the same archive. Older builds
including [0.1.9](https://github.com/dcc-mcp/dcc-assistant/actions/runs/52538812930)
and [0.1.8](https://github.com/dcc-mcp/dcc-assistant/actions/runs/52506511721)
retain their own exact pins and require matching SDK installations.

The initial reconnect in 0.1.9 uses the existing transport. To test a cold
Desktop from a full UE5 kit, set `DCC_BUDDY_LAUNCH_DESKTOP=1` for that
editor process only and open the panel explicitly. The shared SDK handles
the verified protocol request on its worker. The native UE4 companion has
its own [first-read activation](legacy/ue418/README.md#ownership-and-performance).
No launch hint grants access or replays a pending write.

Both hosts use the packaged conversation in this release. UE 5.5.4 ships
Chromium 90 on Windows and the pinned AuroraView dock enforces
`frame-src 'none'`. The adapter removes the optional workbench hint before
SDK session admission and blocks workbench input. The UE 4.18 native
companion has no verified Desktop frame binding. Its generated document
keeps local scripts and styles, denies connections and disables frames.
The original CI entry retains its loopback frame policy. Neither Unreal
host grants native capabilities to another document. Object selection and
file reveal are unavailable in these Unreal hosts, including with web 0.1.11.

The 0.1.11 client pauses scheduled reads while its document is hidden.
Showing it reconciles a full snapshot. The UE4 bootstrap also pauses identity
retries before mount. A superseded broker cannot impose its retry delay on
a new publication. Each read gives successive transport calls the remainder
of a 62-second budget, below the 65-second bridge timeout. Only the verified
host document owns the connection. Closing the panel retires late results.

The 2 MiB Unreal transports allow at most one 1 MiB image in eight files.
The earlier 64 KiB dock limits images to 32 KiB. Lower runtime quotas
including zero still apply. The SDK's full multi-image budget requires
an 18 MiB message envelope and explicit broker limits.

For 0.1.7 through 0.1.11, `show()` returns while one worker verifies the archive. Only
the editor thread creates reflected assets and opens the dock. The loop
yields between files after 4 ms. A single property conversion or the final
native mount can take longer. Repeated opens share the pending job. Closing,
unregistering or losing the owner discards late results. The handler is
created only after verification and an ownership check.

UE 5.5's CEF document can lose line endings during loading. The dock keeps
the SDK bootstrap as an escaped string until the local bridge is ready,
then restores the original source in a script element. The 4.18 companion
continues to use its own fixed WebView2 entry.

### Shared conversation and local input

The 0.1.6 entry selects the [verified main build](https://github.com/dcc-mcp/dcc-assistant/actions/runs/51216754418)
at `a2e8340c957df5700e5bf29a17ae6cdba9dd6208`. Both Unreal paths validate
all 112 members. Existing kits can still supply the earlier 0.1.6 SDK pin
`95dbde75099682510d2cd11c6620d0e7527b91401cb42843efcd708fbd710f6a`.
The UE5 dock uses the host SDK for scoped follow-ups. The UE 4.18 native
bridge keeps its existing capabilities and does not advertise follow-ups.

Version 0.1.6 reads a small set of Desktop defaults on each full snapshot.
The engine can supply its own theme. The panel uses the shared chat font,
public activity display and preferred recognition language when supported.
The Unreal 5 dock checks its idle lifetime at most five times per second.
Interactive bridge calls still verify ownership on every operation.
This check is independent of the native renderer's frame rate.

The 0.1.5 archive adds a shared reading layout, optional native dictation and
project selection. The editor starts with no project. In Code mode the
system folder picker returns a display name and a session-bound ID. Only
filtered entry names reach the model. A project is never handed to another
editor. The microphone starts only after a user gesture. Finish places the
transcription in the draft. Cancel discards it.

For 0.1.3 and newer, stage a kit with the corresponding SDK source lock.
The UE5 dock reads the installed release pin and verifies every file. Check
the installed kit with `python -I -B tests/verify_motion_candidate.py <installed-current>`.
For 0.1.7 through 0.1.11 this also checks the module graph, styles, flattened CEF document
and handoffs with the real SDK, a simulated dock and an in-memory transport.
Add `--plugin <staged-native-plugin>` to check the compiled module and
every manifest digest. A standalone plugin also needs its trusted
`--service-sha256`.
The UE4.18 builder verifies the reviewed ZIP before compiling its own
asset table. Use `--verify-release` on its own to inspect that table offline.

The native session worker keeps progress, project and dictation calls out
of Slate's paint path. It rechecks the registration and loopback descriptor.
Only a read may reconnect. A lost write is never resubmitted automatically.
Rebuild the native companion whenever the binding list changes.

### Local motion candidate

The separate [host SDK](https://github.com/dcc-mcp/dcc-assistant-host)
motion preview uses Desktop mode and ships no standalone service. Keep its
SDK, dock and ZIP together. The candidate shares the 0.1.0 filename with
the original release. It uses a separate build lock.
For this oversized ZIP the dock uses the active SDK's exact
`bundle.PIN` object, even when called without a release argument by the
kit launcher. A supplied copy of the pin is rejected. The SDK verifies the
reviewed filename, exact byte count, SHA-256 and every member against its
motion lock. Ordinary archives and unpinned inspection keep the 8 MiB limit.

The motion preview does not establish handoff support. Use the reviewed
0.1.1 Web build with a compatible SDK and broker to verify handoff v1.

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

To exercise a trusted SDK wheel without installing it, use
`python -I -B -S tests/verify_web_release.py <archive> --sdk-wheel <wheel> --sdk-sha256 <digest>`.
The test checks local asset resolution and exercises the real SDK bridge
with simulated Unreal and HTTP boundaries. Run it once per ZIP. The 0.1.1
case checks handoff negotiation, receipt, explicit reference and rejection
of forged IDs. The 0.1.0 case checks ordinary sending with a legacy broker.
