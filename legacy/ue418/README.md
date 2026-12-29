# DCC Buddy for Unreal Editor 4.18 on Win64

This companion is for the Windows 64-bit **Editor**. It opens an owned, resizable WebView2 window via the AuroraView C API. The UE 5 Python dock has its own entry point. The UE 4.18 build does not require PythonScriptPlugin or expose a packaged game entry.

## Requirements

- A 4.18 development editor, matching MSVC build tools and Windows SDK. The validation build targeted 4.18.3, build ID `3709383`. Build against the actual editor that will load the plugin.
- A compatible [DCC-MCP Unreal](https://github.com/dcc-mcp/dcc-mcp-unreal/pull/310) editor plugin with `IDccMcpUnrealIdentity418.h`, plus a launcher with native skill discovery. The launcher must own the registered server directly or as its immediate child.
- A matching AuroraView source checkout and Win64 Release build of `auroraview_ffi.dll` with the fixed asset capability. Install WebView2 separately. The staging probe verifies the feature before accepting the DLL.
- Python 3.11+ on the **build** machine and the complete source checkout. Use
  the [versioned ZIP table](../../README.md#reviewed-web-releases) for the
  exact build. Staging the pinned 0.1.11 CI archive requires no installed
  Python SDK. The 0.1.1 handoff build remains available.
- For the separate [local motion candidate](../../README.md#local-motion-candidate),
  use the matching SDK from a verified kit on the build machine. A trusted
  builder calls `stage(archive, bundle.PIN, ...)` with the actual SDK pin.
  Its motion reader checks the exact size, hash and full asset inventory.
  The published release CLI stays on the reviewed table. Unpinned inspection
  cannot open archives over 8 MiB. Native build inputs and service receipt
  checks still apply. Do not substitute this ZIP for the 0.1.1 handoff build.
- A local Gateway and a configured model provider. Use the enabled Desktop broker or a trusted DCC Buddy service build. No engine binary, model or credential is part of this repository.

## Choose the native launcher

The [external CPython route](../../docs/python-sidecar.md) uses the operating machine's CPython 3.12 and locally verified official wheels. It requires the native editor changes in [DCC-MCP Unreal PR #310](https://github.com/dcc-mcp/dcc-mcp-unreal/pull/310), including the isolated interpreter launch option. The original frozen [reference launcher](../../docs/ue418-launcher.md) is retained only for comparison with the earlier QA build.

The C++ handoff test confirmed a distinct interpreter launcher and server process through the live Gateway. It does not replace a licensed editor smoke test.

## Stage and build

Run from this repository. Set `$av` and `$adapter` to your matching AuroraView
and DCC-MCP Unreal checkouts, `$runtime` to the reviewed `auroraview_ffi.dll`,
`$archive` to the reviewed web ZIP and `$engine` to the installation directory
containing `Engine/`. Use a fresh local output directory. Never replace a
plugin while that project is open.

For a standalone build, set `$broker` to the trusted build directory containing
`dcc-buddy-service.exe` and `build-receipt.json`. Confirm the receipt through
the release channel before use. The builder checks its `web_sha256` against
the pinned archive and `service_sha256` against the copied executable. The
optional `--assistant-service-sha256` argument adds an independent digest
constraint. For Desktop-managed sessions omit all three service options.

### Offline rebuild using existing UBT inputs

For the same installed UE 4.18.3 build and unchanged module rules, set
`$ubt` to the trusted **HostProject/Plugins/AuroraViewAssistant418** directory
from a previous native-owner BuildPlugin run. It must still point to the
original engine and contain the UBT unity compiler and DLL linker responses,
definitions and `Binaries/Win64/UE4Editor.modules`. Use the original x64 MSVC
developer shell. The tested toolchain used Visual Studio 2017 Build Tools
14.16, Windows SDK 8.1 and the installed Windows 10 UCRT.

```powershell
$source = Join-Path $stage 'AuroraViewAssistant418'
$service = Join-Path $broker 'dcc-buddy-service.exe'
$receipt = Join-Path $broker 'build-receipt.json'
python -I -B -S scripts/stage_ue418_assistant.py $archive --verify-release
if ($LASTEXITCODE) { throw 'Web verification failed' }
$inputs = @(
  $archive, '--auroraview-root', $av, '--runtime', $runtime,
  '--dcc-mcp-unreal-root', $adapter, '--assistant-service', $service,
  '--service-receipt', $receipt, '--assistant-service-sha256', $serviceSha,
  '--ubt-plugin-root', $ubt, '--engine-root', $engine, '--output', $source
)
python -I -B -S scripts/stage_ue418_assistant.py @inputs
if ($LASTEXITCODE) { throw 'Offline build failed' }
```

Create `$stage` first. Set `$serviceSha` to the reviewed lowercase service
digest or remove the independent digest argument if using the receipt alone.
The script compiles one new unity object and links a new Win64 module with
the existing UBT flags, shared PCH and engine libraries. It leaves the prior
build and installed engine untouched. The output includes fresh binaries,
the module map and all staged resources. This path does not run UBT or
AutomationTool, regenerate engine inputs or start an editor. Changing
toolchains, module rules or engine builds requires a fresh UBT build.

### Full BuildPlugin path

Without matching UBT inputs, stage source first and use the standard engine
build process on your build machine. Choose a separate fresh `$out`.

```powershell
$descriptor = Join-Path $stage "AuroraViewAssistant418\AuroraViewAssistant418.uplugin"
$source = Split-Path -Parent $descriptor
$inputs = @(
  $archive, "--auroraview-root", $av, "--runtime", $runtime,
  "--dcc-mcp-unreal-root", $adapter, "--output", $source
)
# For a standalone build, also supply the reviewed local service.
# $inputs += @("--assistant-service", $service, "--service-receipt", $receipt)
python -I -B -S scripts/stage_ue418_assistant.py @inputs
if ($LASTEXITCODE) { throw "Staging failed" }
& "$engine\Engine\Binaries\DotNET\AutomationTool.exe" BuildPlugin "-Plugin=$descriptor" "-Package=$out" -NoTargetPlatforms -nocompile
if ($LASTEXITCODE) { throw "Editor build failed" }
```

The staging tool uses the same ZIP pins as the UE5 dock. It preserves archive
members and licenses and adds a plugin-owned entry page. It compiles the
exact runtime, optional service and asset hashes into the module. Rebuild
after changing any input. Passing only a ZIP reports its structure without
approving it. Omitting the adapter source selects the disconnected diagnostic
build.

For focused chat, verify the raw archive with
`python -I -B -S scripts/stage_ue418_assistant.py <archive> --release 0.1.11 --verify-release`.
Stage the native-owner build with the same `--release 0.1.11` and
`--dcc-mcp-unreal-root`. All six bindings stay scoped to the local registration.
After any web change, relink the module and check it against a kit with the
same pin using
`python -I -B -S tests/verify_motion_candidate.py <installed-current> --plugin <plugin>`.

The fixed-assets document keeps the packaged conversation. It never opens
a Desktop iframe or offers file reveal or object selection. A 2 MiB request can contain one image and up to eight
attachments in total. File counts, image counts and combined decoded bytes
are checked against the current snapshot before sending the complete turn.

## Install in an isolated project

1. Put each supported editor plugin in its own directory below the project's `Plugins` directory. Include the descriptor, binaries, resources, third-party runtime and notices. Preserve existing installation backups. Enable `DccMcpUnreal` and `AuroraViewAssistant418` in the project.
2. Before starting the editor set `DCC_MCP_UNREAL_RUNTIME=native`, `DCC_MCP_SERVER_EXECUTABLE` to the native Python executable and `DCC_MCP_UNREAL_SIDECAR_SCRIPT` to the staged entry script. For a frozen installation use only the trusted executable path instead. Set `DCC_MCP_GATEWAY_PORT` to the local gateway port. The raw Core server alone lacks the native Unreal catalog. The host and service use the same `CUEMESH_HOME`.
3. Start compatible Desktop with `DCC_BUDDY_EMBEDDED_ASSISTANT=1`. For a standalone build with a packaged service, set `DCC_BUDDY_AUTOSTART=1` on the editor instead. No public firewall rule is needed.
4. Choose **DCC Buddy → Open Assistant**, create a conversation and use the current-level inspection action. Match the receipt to the exact editor PID, full UUID, level name and actor count. Close with **DCC Buddy → Close Assistant**. Console aliases are `AuroraView.Assistant418.Open` and `AuroraView.Assistant418.Close`.
5. For removal, close the editor, disable these plugins and remove only the project directories that you installed. Preserve a shared DCC-MCP Unreal installation used by other tools.

## Ownership and performance

An explicit **Open Assistant** in a Desktop-managed build can request one
`dcc-buddy://launch` activation on the worker. Only a missing descriptor or
an initial connection refusal qualifies. The handler must register an empty
`URL Protocol` marker and the quoted local `dcc-mcp-desktop.exe` command
with exactly `--protocol "%1"`. The hint carries the editor's own PID and
canonical UUIDv4. It never grants access. An invalid handler, a timeout,
an HTTP denial or a later Desktop exit cannot trigger another launch.
Set `DCC_BUDDY_LAUNCH_DESKTOP=0` to opt out. Standalone builds and
`DCC_BUDDY_AUTOSTART=1` bypass Desktop activation entirely.

The game thread reads the modular feature and publishes value snapshots. A separate worker owns FFI calls, asset checks, the bounded native request queue and WinHTTP. The frontend receives only a typed read/dispatch interface. The native session validates the selected conversation, operation, expiry, event cursor and attachment sizes. A missing registration interrupts the current grant and keeps the window available. A different nonempty registration cannot inherit the window. Reopen after a replacement. Requests that can change a conversation are never automatically replayed.

This implementation avoids using the old in-engine CEF as the runtime for a modern ES module package. The worker's mailbox interval is independent of the WebView2 presentation rate. A successful build, a chat response or a 60 Hz limit does not establish sustained 60 FPS.

## Verify without launching an editor

From an x64 MSVC development shell run the following.

```powershell
python -B tests/ue418_assistant_test.py
node --test tests/ue418/lifecycle.test.mjs
python -B -S tests/ue418/verify_native.py --auroraview-root $av --engine-root $engine --dcc-mcp-unreal-root $adapter --archive $archive --no-listen
python -I -B -S tests/ue418/session_test.py --engine-root $engine --no-listen
python -I -B -S tests/verify_web_release.py $archive --sdk-wheel $sdk --sdk-sha256 $sdkSha --plugin $source --service-sha256 $serviceSha
```

Use a trusted handoff-capable SDK wheel and its SHA-256 for `$sdk` and
`$sdkSha`. Omit the service digest in the last test for a Desktop-only build.
The mock ABI test verifies the exact fixed resource list without creating a
renderer. The session test runs first-read recovery, refusal, denial,
explicit exit, write isolation and native handoff cases through pipes with
no WinHTTP or TCP listener. Omitting `--no-listen` runs the separate loopback
transport tests. The final test checks original ZIP bytes, generated entries,
the compiled file hashes and the UE5 SDK contract. None of these checks
certifies GPU rendering, editor ownership or live service authorization.
