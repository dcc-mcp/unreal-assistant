# DCC Buddy for Unreal Editor 4.18 on Win64

This companion is for the Windows 64-bit **Editor**. It opens an owned, resizable WebView2 window via the AuroraView C API. The UE 5 Python dock has its own entry point. The UE 4.18 build does not require PythonScriptPlugin or expose a packaged game entry.

## Requirements

- A 4.18 development editor, matching MSVC build tools and Windows SDK. The validation build targeted 4.18.3, build ID `3709383`. Build against the actual editor that will load the plugin.
- A compatible [DCC-MCP Unreal](https://github.com/dcc-mcp/dcc-mcp-unreal/pull/310) editor plugin with `IDccMcpUnrealIdentity418.h`, plus a launcher with native skill discovery. The launcher must own the registered server directly or as its immediate child.
- A matching AuroraView source checkout and Win64 Release build of `auroraview_ffi.dll` with the fixed asset capability. Install WebView2 separately. The staging probe verifies the feature before accepting the DLL.
- [DCC Buddy host SDK](https://github.com/dcc-mcp/dcc-assistant-host) and Python 3.11+ on the **build** machine. The original reviewed `dcc-assistant-web-0.1.0.zip` has SHA-256 `11b3018e1251218a355ab3ef6ded7e3ac9701762fc336c629fa2af58ee6892f2`.
- For the separate local motion candidate, use the matching candidate SDK from the same verified kit. Only the exact candidate bundle recorded in `motion-candidate.lock.json` qualifies. Verify the installed SDK's pin, archive byte count, SHA-256 and per-file inventory together. Unpinned inspection stays limited to 8 MiB. The staging command still needs the native build inputs below. See the SDK's `docs/motion-candidate.md`.
- A local Gateway and a configured model provider. Use the enabled Desktop broker or a trusted DCC Buddy service build. No engine binary, model or credential is part of this repository.

## Choose the native launcher

The [external CPython route](../../docs/python-sidecar.md) uses the operating machine's CPython 3.12 and locally verified official wheels. It requires the native editor changes in [DCC-MCP Unreal PR #310](https://github.com/dcc-mcp/dcc-mcp-unreal/pull/310), including the isolated interpreter launch option. The original frozen [reference launcher](../../docs/ue418-launcher.md) is retained only for comparison with the earlier QA build.

The C++ handoff test confirmed a distinct interpreter launcher and server process through the live Gateway. It does not replace a licensed editor smoke test.

## Stage and build

From this repository set `$av`, `$adapter`, `$runtime`, `$archive` and `$engine` to your trusted checkouts, build inputs and 4.18 installation. Choose a short, fresh output path on a local drive. Use a clean plugin source directory and a separate build output. Never replace a plugin while that project is open.

```powershell
$descriptor = Join-Path $stage "AuroraViewAssistant418\AuroraViewAssistant418.uplugin"
$source = Split-Path -Parent $descriptor
$inputs = @(
  $archive, "--auroraview-root", $av, "--runtime", $runtime,
  "--dcc-mcp-unreal-root", $adapter, "--output", $source
)
# For a standalone build, also supply the reviewed local service.
# $inputs += @("--assistant-service", $service)
python -B scripts/stage_ue418_assistant.py @inputs
if ($LASTEXITCODE) { throw "Staging failed" }
& "$engine\Engine\Binaries\DotNET\AutomationTool.exe" BuildPlugin "-Plugin=$descriptor" "-Package=$out" -NoTargetPlatforms -nocompile
if ($LASTEXITCODE) { throw "Editor build failed" }
```

The staging tool reads the pin from the installed SDK. It preserves the original archive members and licenses and adds the plugin-owned entry page. It records the exact DLL, service and asset hashes in generated native input. Rebuild after changing any input. Running the tool with only a ZIP reports its structure and does not approve it. Omitting the adapter source selects the disconnected diagnostic build.

## Install in an isolated project

1. Put each supported editor plugin in its own directory below the project's `Plugins` directory. Include the descriptor, binaries, resources, third-party runtime and notices. Preserve existing installation backups. Enable `DccMcpUnreal` and `AuroraViewAssistant418` in the project.
2. Before starting the editor set `DCC_MCP_UNREAL_RUNTIME=native`, `DCC_MCP_SERVER_EXECUTABLE` to the native Python executable and `DCC_MCP_UNREAL_SIDECAR_SCRIPT` to the staged entry script. For a frozen installation use only the trusted executable path instead. Set `DCC_MCP_GATEWAY_PORT` to the local gateway port. The raw Core server alone lacks the native Unreal catalog. The host and service use the same `CUEMESH_HOME`.
3. Start compatible Desktop with `DCC_BUDDY_EMBEDDED_ASSISTANT=1`. For a standalone build with a packaged service, set `DCC_BUDDY_AUTOSTART=1` on the editor instead. No public firewall rule is needed.
4. Choose **DCC Buddy → Open Assistant**, create a conversation and use the current-level inspection action. Match the receipt to the exact editor PID, full UUID, level name and actor count. Close with **DCC Buddy → Close Assistant**. Console aliases are `AuroraView.Assistant418.Open` and `AuroraView.Assistant418.Close`.
5. For removal, close the editor, disable these plugins and remove only the project directories that you installed. Preserve a shared DCC-MCP Unreal installation used by other tools.

## Ownership and performance

The game thread reads the modular feature and publishes value snapshots. A separate worker owns FFI calls, asset checks, the bounded native request queue and WinHTTP. The frontend receives only a typed read/dispatch interface. The native session validates the selected conversation, operation, expiry, event cursor and attachment sizes. A missing registration interrupts the current grant and keeps the window available. A different nonempty registration cannot inherit the window. Reopen after a replacement. Requests that can change a conversation are never automatically replayed.

This implementation avoids using the old in-engine CEF as the runtime for a modern ES module package. The worker's mailbox interval is independent of the WebView2 presentation rate. A successful build, a chat response or a 60 Hz limit does not establish sustained 60 FPS.

## Verify without launching an editor

From an x64 MSVC development shell run the following.

```powershell
python -B tests/ue418_assistant_test.py
python -B tests/ue418/verify_native.py --auroraview-root $av --engine-root $engine --dcc-mcp-unreal-root $adapter
python -B tests/ue418/session_test.py --engine-root $engine
```

The first suite validates staging and resource limits. The native suites compile against installed engine headers and exercise lifecycle, cancellation, strict request validation and session handoff using temporary local fixtures. They do not certify a real GPU, editor or model.
