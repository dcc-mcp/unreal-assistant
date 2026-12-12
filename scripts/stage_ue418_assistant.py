"""Inspect a shared Assistant archive or stage a separate UE 4.18 source plugin."""

import argparse
import hashlib
import io
import json
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from html.parser import HTMLParser
from pathlib import Path

from native_inputs import sha256, validate_win64_dll

PLUGIN = "AuroraViewAssistant418"
TEMPLATE = Path(__file__).resolve().parents[1] / "legacy/ue418"
MODULE = Path("Source") / PLUGIN
DLL = Path("ThirdParty/AuroraView/auroraview_ffi.dll")
WEB = Path("Resources/Assistant")
PANEL = "assistant-entry.html"
BRIDGE = "assistant-entry.js"
MAX_ARCHIVE = 8 * 1024 * 1024
MAX_UNPACKED = 32 * 1024 * 1024
RESERVED = re.compile(r"(?:aux|con|nul|prn|com[0-9]|lpt[0-9])(?:\.|$)", re.I)
REQUIRED = {"index.html", "host.js", "LICENSE", "NOTICE", "legal/THIRD-PARTY-NOTICES.txt"}


class _Entry(HTMLParser):
    def __init__(self):
        super().__init__()
        self.modules = []
        self.styles = []
        self.references = []

    def handle_starttag(self, tag, attrs):
        if tag == "base":
            raise ValueError("Assistant entry cannot redirect its asset base")
        self.references.extend(value for name, value in attrs if name in ("src", "href"))
        props = dict(attrs)
        if tag == "script" and props.get("type") == "module":
            self.modules.append(props.get("src"))
        if tag == "link" and props.get("rel") == "stylesheet":
            self.styles.append(props.get("href"))


def _small_archive(archive, release):
    with archive.open("rb") as source:
        data = source.read(MAX_ARCHIVE + 1)
    if len(data) > MAX_ARCHIVE:
        raise ValueError("Assistant archive is too large")
    digest = hashlib.sha256(data).hexdigest()
    if release is not None and digest != release.sha256:
        raise ValueError("Assistant archive SHA-256 mismatch")

    files = {}
    seen = set()
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        entries = package.infolist()
        if len(entries) > 512 or sum(item.file_size for item in entries) > MAX_UNPACKED:
            raise ValueError("Assistant archive exceeds resource limits")
        for item in entries:
            name = item.filename
            if (name != item.orig_filename or len(name) > 240 or name.lower() in seen
                    or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
                    or any(not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", part)
                           or part.endswith(".") or RESERVED.match(part) for part in name.split("/"))):
                raise ValueError("Invalid or duplicate Windows asset name")
            seen.add(name.lower())
            files[name] = package.read(item)

    return digest, files


def _read_archive(archive, release):
    if release is not None and archive.name != release.filename:
        raise ValueError("Unexpected Assistant release filename")
    if archive.stat().st_size > MAX_ARCHIVE:
        if release is None:
            raise ValueError("Assistant archive is too large for unpinned inspection")
        try:
            from dcc_assistant_host.motion_archive import read_pinned
        except ImportError as exc:
            raise ValueError("Assistant archive is too large for this SDK") from exc
        files = read_pinned(archive, release)
        digest = release.sha256
    else:
        digest, files = _small_archive(archive, release)
    if any(not files.get(name) for name in REQUIRED):
        raise ValueError("Incomplete Assistant release")
    entry = _Entry()
    entry.feed(files["index.html"].decode("utf-8"))
    entry.close()
    if (not entry.modules or not entry.styles
            or any(not ref or not ref.startswith("./assets/") for ref in entry.modules + entry.styles)
            or any(not ref or not ref.startswith("./") or not files.get(ref[2:])
                   for ref in entry.references)):
        raise ValueError("Missing or nonlocal Assistant entry assets")
    return digest, files


def inspect_archive(archive):
    """Read-only structural check. This result never authorizes staging."""
    digest, files = _read_archive(archive, None)
    return {"sha256": digest, "members": len(files), "unpacked_bytes": sum(map(len, files.values())),
            "release_authorized": False, "status": "structure_only"}


def _panel_files(files):
    """Generate a closed local document alongside the original archive."""
    if {PANEL, BRIDGE}.intersection(name.lower() for name in files):
        raise ValueError("Reserved native entry filename")
    entry = _Entry()
    entry.feed(files["index.html"].decode("utf-8"))
    entry.close()
    styles = "".join(f'<link rel="stylesheet" href="{ref}">' for ref in entry.styles)
    html = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>DCC Buddy</title>' + styles +
        f'<script type="module" src="./{BRIDGE}"></script></head>'
        '<body><main id="root">DCC Buddy · 正在连接</main></body></html>'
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


def stage(archive, release, auroraview_root, runtime, destination, adapter_root=None, service=None):
    """Called by a trusted installer with its reviewed release and local native build."""
    if release is None:
        raise ValueError("A reviewed Assistant release pin is required")
    if destination.exists() or destination.is_symlink():
        raise ValueError("Use a new plugin directory")
    if runtime.name != DLL.name:
        raise ValueError("Expected the native auroraview_ffi.dll")
    digest, files = _read_archive(archive, release)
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
            shutil.copyfile(service, root / helper)
            manifest.append((helper.as_posix(), sha256(root / helper)))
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
        root.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--auroraview-root", type=Path)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--dcc-mcp-unreal-root", type=Path, help="Trusted checkout matching the installed adapter.")
    parser.add_argument("--assistant-service", type=Path, help="Trusted Windows DCC Buddy broker from the same build.")
    parser.add_argument("--output", type=Path, help="Fresh plugin directory. Omit for read-only inspection.")
    args = parser.parse_args()
    if args.output is None:
        print(json.dumps(inspect_archive(args.archive), indent=2))
    else:
        if not args.auroraview_root or not args.runtime:
            parser.error("Staging requires --auroraview-root and --runtime")
        try:
            from dcc_assistant_host.bundle import PIN
        except ImportError:
            parser.error("Staging needs the trusted host package providing dcc_assistant_host.bundle.PIN")
        if PIN is None:
            parser.error("No reviewed Assistant release is pinned in the host package")
        stage(args.archive, PIN, args.auroraview_root, args.runtime, args.output,
              args.dcc_mcp_unreal_root, args.assistant_service)
