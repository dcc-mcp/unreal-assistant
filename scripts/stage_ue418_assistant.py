"""Inspect a shared Assistant archive or stage a separate UE 4.18 source plugin."""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# Use the checkout's release table even from an isolated build interpreter.
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "src")]
try:
    from native_inputs import sha256, validate_win64_dll
    from ue418_offline import build_module

    from unreal_assistant._web import (
        RELEASE_VERSIONS,
        entry_styles,
        read_archive,
        read_build_inputs,
        verify_release,
        web_release,
    )
finally:
    del sys.path[:2]

PLUGIN = "AuroraViewAssistant418"
TEMPLATE = Path(__file__).resolve().parents[1] / "legacy/ue418"
MODULE = Path("Source") / PLUGIN
DLL = Path("ThirdParty/AuroraView/auroraview_ffi.dll")
WEB = Path("Resources/Assistant")
PANEL = "assistant-entry.html"
BRIDGE = "assistant-entry.js"


def inspect_archive(archive):
    """Read-only structural check. This result never authorizes staging."""
    digest, files, _ = read_archive(archive, None)
    return {"sha256": digest, "members": len(files), "unpacked_bytes": sum(map(len, files.values())),
            "release_authorized": False, "status": "structure_only"}


def _panel_files(files):
    """Generate a closed local document alongside the original archive."""
    if {PANEL, BRIDGE}.intersection(name.lower() for name in files):
        raise ValueError("Reserved native entry filename")
    styles = "".join(f'<link rel="stylesheet" href="./{name}">' for name in entry_styles(files))
    html = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="referrer" content="no-referrer">'
        # The native companion has no authenticated workbench frame binding.
        '<meta http-equiv="Content-Security-Policy" content="'
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; connect-src 'none'; frame-src 'none'; "
        "base-uri 'none'; form-action 'none'; object-src 'none'\">"
        '<title>DCC Buddy</title>' + styles +
        f'<script type="module" src="./{BRIDGE}"></script></head>'
        '<body><main id="root">Unreal 助手 · 正在连接</main></body></html>'
    )
    return {PANEL: html.encode("utf-8"), BRIDGE: (TEMPLATE / BRIDGE).read_bytes()}


def _verify_fixed_runtime(runtime):
    """Probe only a trusted native build input in a short-lived child.

    A test-only DLL exports the v1 ABI but cannot create a renderer. Keep this
    separate from read-only archive inspection, which never loads native code.
    """
    probe = """
import ctypes, sys
api = ctypes.WinDLL(sys.argv[1], winmode=0x1100)
sys.exit(0 if api.av_abi_version() == 1 and api.av_client_features() & 1 else 1)
"""
    if sys.platform != "win32":
        raise ValueError("The fixed native runtime requires a Win64 build host")
    result = subprocess.run([sys.executable, "-IBS", "-c", probe, str(runtime.resolve())],
                            capture_output=True, timeout=12, check=False)
    if result.returncode:
        raise ValueError("Use a release auroraview_ffi.dll with native fixed_assets support")


def stage(archive, release, auroraview_root, runtime, destination, adapter_root=None,
          service=None, service_sha256=None, *, service_receipt=None,
          ubt_plugin_root=None, engine_root=None):
    """Called by a trusted installer with its reviewed release and local native build."""
    if release is None:
        raise ValueError("A reviewed Assistant release pin is required")
    if destination.exists() or destination.is_symlink():
        raise ValueError("Use a new plugin directory")
    if runtime.name != DLL.name:
        raise ValueError("Expected the native auroraview_ffi.dll")
    digest, files, _ = read_build_inputs(archive, release)
    if service_receipt is not None:
        receipt = json.loads(service_receipt.read_text(encoding="utf-8-sig"))
        if (not isinstance(receipt, dict) or receipt.get("web_sha256") != digest
                or not isinstance(receipt.get("service_sha256"), str)
                or (service_sha256 is not None and receipt["service_sha256"] != service_sha256)):
            raise ValueError("DCC Buddy build receipt does not match the web and service pair")
        service_sha256 = receipt["service_sha256"]
    if service_sha256 is not None and service is None:
        raise ValueError("A service digest requires --assistant-service")
    offline = ubt_plugin_root is not None or engine_root is not None
    if offline and not (adapter_root and ubt_plugin_root and engine_root):
        raise ValueError("Offline build needs the native adapter, UBT plugin and engine roots")
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        root = Path(temp) / PLUGIN
        private = root / MODULE / "Private"
        private.mkdir(parents=True)
        (root / MODULE / "Public").mkdir()
        for path in (Path(PLUGIN + ".uplugin"), MODULE / (PLUGIN + ".Build.cs"),
                     MODULE / "Public/IAssistant418Registration.h",
                     MODULE / "Private/AssistantMenu.h", MODULE / "Private/AssistantMenu.cpp",
                     MODULE / "Private/AssistantStatus.h", MODULE / "Private/AssistantLoopback.h",
                     MODULE / "Private/AssistantProbe.h",
                     MODULE / "Private/Assistant418.h", MODULE / "Private" / (PLUGIN + ".cpp")):
            shutil.copyfile(TEMPLATE / path, root / path)
        if adapter_root is not None:
            for name in ("AssistantSession.cpp", "AssistantSession.h", "AssistantRun.h"):
                shutil.copyfile(TEMPLATE / MODULE / "Private" / name, private / name)
            if service is None:
                launch = "AssistantLaunch.h"
                shutil.copyfile(TEMPLATE / MODULE / "Private" / launch, private / launch)
            files.update(_panel_files(files))
        elif service is not None:
            raise ValueError("An automatic service requires a native registration provider")
        shutil.copyfile(auroraview_root / "bindings/c/include/auroraview.h", private / "auroraview.h")
        if adapter_root is not None:
            # Use the adapter's own public ABI. No link dependency or module load.
            public = adapter_root / "unreal/plugin/Source/DccMcpUnreal/Public"
            header = "IDccMcpUnrealIdentity418.h"
            shutil.copyfile(public / header, private / header)
            for notice in ("LICENSE", "NOTICE"):
                shutil.copyfile(adapter_root / notice, root / ("dcc-mcp-unreal-" + notice))
        (private / "AssistantOwner.inl").write_text(
            f"#define AV418_DCC_MCP_OWNER {int(adapter_root is not None)}\n"
            f"#define AV418_PACKAGED_SERVICE {int(service is not None)}\n", encoding="ascii"
        )
        (root / DLL.parent).mkdir(parents=True)
        # UE 4.18 BuildPlugin only includes Binaries/ThirdParty by default.
        # Keep the pinned runtime path, attribution and release marker intact.
        (root / "Config").mkdir()
        (root / "Config/FilterPlugin.ini").write_text(
            "[FilterPlugin]\n/ThirdParty/AuroraView/...\n/AssistantRelease.sha256\n"
            "/dcc-mcp-unreal-LICENSE\n/dcc-mcp-unreal-NOTICE\n", encoding="ascii"
        )
        shutil.copyfile(auroraview_root / "LICENSE", root / DLL.parent / "LICENSE")
        # Probe the trusted input, never a DLL under the pending output
        # directory: the Windows loader can transiently prevent its rename.
        validate_win64_dll(runtime)
        runtime_digest = sha256(runtime)
        if adapter_root is not None:
            _verify_fixed_runtime(runtime)
        shutil.copyfile(runtime, root / DLL)
        if sha256(root / DLL) != runtime_digest:
            raise ValueError("Native runtime changed during staging")
        manifest = [(DLL.as_posix(), runtime_digest)]
        if service is not None:
            # Only a build-time input can choose this executable.
            if service.name != "dcc-buddy-service.exe" or not service.is_file() or service.is_symlink():
                raise ValueError("Expected a trusted dcc-buddy-service.exe")
            helper = DLL.parent / service.name
            expected = sha256(service) if service_sha256 is None else service_sha256
            shutil.copyfile(service, root / helper)
            if sha256(root / helper) != expected:
                raise ValueError("DCC Buddy service SHA-256 mismatch")
            manifest.append((helper.as_posix(), expected))
        for name, content in sorted(files.items()):
            asset = WEB / name
            (root / asset.parent).mkdir(parents=True, exist_ok=True)
            (root / asset).write_bytes(content)
            manifest.append((asset.as_posix(), hashlib.sha256(content).hexdigest()))
        # Names have passed the strict ASCII path allowlist above. Compile
        # the expected bytes into the module, outside the served asset tree.
        (private / "AssistantFiles.inl").write_text(
            "".join(f'{{L"{name}", "{checksum}"}},\n' for name, checksum in manifest),
            encoding="ascii",
        )
        (root / "AssistantRelease.sha256").write_text(f"{digest}  {archive.name}\n", encoding="ascii")
        if ubt_plugin_root is not None:
            build_module(root, ubt_plugin_root, engine_root)
        root.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--release", choices=RELEASE_VERSIONS,
                        help="Require an exact reviewed release.")
    parser.add_argument("--auroraview-root", type=Path)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--dcc-mcp-unreal-root", type=Path, help="Trusted checkout matching the installed adapter.")
    parser.add_argument("--assistant-service", type=Path, help="Trusted Windows DCC Buddy broker from the same build.")
    parser.add_argument("--assistant-service-sha256", help="Expected SHA-256 of the local broker build.")
    parser.add_argument("--service-receipt", type=Path,
                        help="Trusted broker build-receipt.json binding the service and web SHA-256.")
    parser.add_argument("--ubt-plugin-root", type=Path,
                        help="Recompile using a trusted UE 4.18.3 UBT HostProject plugin build.")
    parser.add_argument("--engine-root", type=Path, help="Matching installed editor root for --ubt-plugin-root.")
    parser.add_argument("--verify-release", action="store_true",
                        help="Check the reviewed ZIP and report each member without staging.")
    parser.add_argument("--output", type=Path, help="Fresh plugin directory. Omit for read-only inspection.")
    args = parser.parse_args()
    selected = web_release(f"dcc-assistant-web-{args.release}.zip") if args.release else None
    if args.verify_release and args.output is not None:
        parser.error("Use --verify-release separately from --output")
    if args.verify_release:
        pin = selected or web_release(args.archive)
        digest, files, styles = verify_release(args.archive, pin)
        print(json.dumps({"version": pin.version, "sha256": digest, "styles": styles,
                          "members": {name: hashlib.sha256(data).hexdigest()
                                      for name, data in sorted(files.items())}}, indent=2))
    elif args.output is None:
        if args.release is not None:
            parser.error("--release cannot be combined with read-only structure inspection; "
                         "use --verify-release to check a reviewed release")
        print(json.dumps(inspect_archive(args.archive), indent=2))
    else:
        if not args.auroraview_root or not args.runtime:
            parser.error("Staging requires --auroraview-root and --runtime")
        stage(args.archive, selected or web_release(args.archive), args.auroraview_root, args.runtime,
              args.output, args.dcc_mcp_unreal_root, args.assistant_service,
              args.assistant_service_sha256, service_receipt=args.service_receipt,
              ubt_plugin_root=args.ubt_plugin_root,
              engine_root=args.engine_root)
