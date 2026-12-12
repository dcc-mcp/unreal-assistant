"""Reconstruct the Win64 UE 4.18 launcher offline. Only verify --smoke runs a copy."""

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

LAUNCHER = "dcc-mcp-unreal.exe"
GATEWAY = "dcc-mcp-server.exe"
ENTRY = "_standalone_entry.py"
CORE = "lib/dcc_mcp_core/"
ADAPTER = "lib/dcc_mcp_unreal/"
CORE_INFO = "dcc_mcp_core-0.22.5.dist-info"
HOST_INFO = "lib/dcc_mcp_unreal-0.2.10.dist-info/METADATA"
SUMS = "SHA256SUMS"
INFO = "BUILD-INFO.json"

# Local reference identities, not signatures or an upstream release attestation.
# Tree hashes use sorted UTF-8 SHA256SUMS lines with LF and relative POSIX paths.
HOST_SUMS = "456f9dbfe45ee84135fcc739427522254b75fcbfa135f3b3726d0671a3759eeb"
PYTHON_INFO = "c732fbdb5702375ea9542b267e9038d1ba3f305454c6409c9894e74651b94577"
CORE_METADATA = "0fe0cb9dddf8570051fb490e3d0e2b649d511af7f1a6d26b0a54204969689aac"
PINS = {
    "host": "294b8c1939ccb4d95ad1f7db3ab5ba54dc86d1b3fd7a426b2a4b32ad0a97a37a",
    "core": "bbde45654f2b9370e3a49d9c10ffb7280b86fc8f17acdb87720d67d240ba595d",
    "adapter": "8e95a7154bbfbed2b3bc6704cd4898c21c92a25783f28d4cecced30a1dc34635",
    "entry": "7c15afd0d6dcf7415f9b06cabf101c9ab2c49e8c7b2b47e49aeba18b6cf4e723",
    "gateway": "6be59db71ca47f80dbd0017f21c72b4c9b1d01495377fd035bed79801f8ba249",
    "runtime": "e4b50feb194786e8235319815d2ad4b6679d120402e22dd3ef85482a3fb9d18b",
    "licenses": "dbad142eddc53e7be622bcdb638001a46f4759d76867d9aeebfab90bac4f0689",
}
SKIP = {
    "__pycache__",
    "pip",
    "ensurepip",
    "idlelib",
    "tkinter",
    "turtledemo",
    "setuptools",
    "_distutils_hack",
    "distutils",
    "lib2to3",
    "unittest",
    "venv",
}
PYTHON_NOTICES = (
    "install/LICENSE.txt",
    "install/tcl/tk8.6/license.terms",
    "install/Lib/site-packages/setuptools-65.6.3.dist-info/LICENSE",
    *(
        f"licenses/LICENSE.{name}.txt"
        for name in (
            "bzip2",
            "cpython",
            "libffi",
            "liblzma",
            "libuuid",
            "openssl",
            "sqlite",
            "tcl",
            "tix",
            "zlib",
        )
    ),
)
RESERVED = re.compile(r"(?:aux|con|nul|prn|com[0-9]|lpt[0-9])(?:\.|$)", re.I)


@dataclass(frozen=True)
class Inputs:
    host: Path
    python_dist: Path
    core: Path
    adapter: Path
    entry: Path
    gateway: Path


def _match(label, actual, expected):
    if actual != expected:
        raise ValueError(f"{label} SHA-256 mismatch")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _lines(digests):
    return "".join(f"{digests[name]}  {name}\n" for name in sorted(digests)).encode()


def _safe_name(name):
    if len(name) > 240 or any(
        not re.fullmatch(r"[A-Za-z0-9_.+-]+", part) or part.endswith(".") or RESERVED.match(part)
        for part in name.split("/")
    ):
        raise ValueError("Unsafe Windows payload name")


def _kind(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("Links and reparse points are not build inputs")
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
        raise ValueError("Only regular files and directories are supported")
    return info


def _directory(path):
    if ".." in path.parts:
        raise ValueError("Use a direct input or output path without parent traversal")
    for item in (*reversed(path.absolute().parents), path.absolute()):
        if not stat.S_ISDIR(_kind(item).st_mode):
            raise ValueError("Expected a directory")


def _file(path):
    info = _kind(path)
    if not stat.S_ISREG(info.st_mode) or info.st_size > 80 * 1024 * 1024:
        raise ValueError("Invalid input type or size")
    return path


def _digest(source):
    if isinstance(source, bytes):
        return _sha(source)
    with _file(source).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _walk(root, *, skip_cache=False):
    for path in root.iterdir():
        if skip_cache and (path.name == "__pycache__" or path.suffix == ".pyc"):
            continue
        if stat.S_ISDIR(_kind(path).st_mode):
            yield from _walk(path, skip_cache=skip_cache)
        else:
            yield path


def _host_files(host):
    raw = _file(host / SUMS).read_bytes()
    _match("Standalone manifest", _sha(raw), HOST_SUMS)
    files = {}
    seen = set()
    for line in raw.decode("ascii").splitlines():
        digest, sep, name = line.partition("  ")
        _safe_name(name)
        if not sep or not re.fullmatch("[0-9a-f]{64}", digest) or name.lower() in seen:
            raise ValueError("Invalid or duplicate standalone manifest entry")
        seen.add(name.lower())
        parts = name.split("/")
        runtime = (
            parts[0] == "lib"
            and name.endswith((".py", ".dll", ".pyd"))
            and not any(p in SKIP or p.startswith("dcc_mcp_") for p in parts)
        )
        if not (
            runtime or name in (LAUNCHER, HOST_INFO) or (len(parts) == 1 and name.endswith(".dll"))
        ):
            continue
        source = host / name
        for parent in source.relative_to(host).parents:
            _kind(host / parent)
        _match("Standalone member", _digest(source), digest)
        if name != HOST_INFO:
            files[name] = source
    if HOST_INFO.lower() not in seen or not {LAUNCHER, "python310.dll"}.issubset(files):
        raise ValueError("Missing standalone version metadata, launcher or Python DLL")
    return files


def _windows_text(source):
    return _file(source).read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


def _sources(inputs):
    runtime = _host_files(inputs.host)
    python = inputs.python_dist
    _match("Python distribution", _digest(python / "PYTHON.json"), PYTHON_INFO)
    _directory(python / "install")
    _match(
        "Python DLL", _digest(python / "install/python310.dll"), _digest(runtime["python310.dll"])
    )
    for name in PYTHON_NOTICES:
        _directory((python / name).parent)
        runtime["licenses/python/" + name] = python / name

    info = inputs.core / CORE_INFO
    _directory(info / "licenses")
    meta = {name: _digest(info / name) for name in ("METADATA", "WHEEL")}
    _match("Core wheel metadata", _sha(_lines(meta)), CORE_METADATA)
    package = inputs.core / "dcc_mcp_core"
    _directory(package)
    for path in _walk(package, skip_cache=True):
        name = path.relative_to(package).as_posix()
        _safe_name(name)
        runtime[CORE + name] = path

    adapter = inputs.adapter / "src/dcc_mcp_unreal"
    _directory(adapter)
    for path in adapter.glob("*.py"):
        if path.name != ENTRY:
            _safe_name(path.name)
            # Match the exact mixed line endings of the connected Win64 snapshot.
            data = _windows_text(path)
            if path.name == "skill_runner.py":
                data = data.replace(b"\r\n", b"\n")
            runtime[ADAPTER + path.name] = data
    if inputs.entry.name != ENTRY:
        raise ValueError("Expected the fixed _standalone_entry.py")
    runtime[ADAPTER + ENTRY] = _windows_text(inputs.entry)
    runtime[GATEWAY] = inputs.gateway
    for name in ("LICENSE", "NOTICE"):
        runtime["licenses/dcc-mcp-unreal/" + name] = _windows_text(inputs.adapter / name)
        runtime["licenses/dcc-mcp-core/" + name] = info / "licenses" / name
    return runtime


def _validate(digests):
    if len({name.lower() for name in digests}) != len(digests):
        raise ValueError("Duplicate Windows payload path")
    groups = {key: {} for key in ("core", "adapter", "host", "licenses", "runtime")}
    for name, digest in digests.items():
        _safe_name(name)
        if name.startswith("licenses/"):
            groups["licenses"][name] = digest
            continue
        groups["runtime"][name] = digest
        if name.startswith(CORE):
            groups["core"][name[len(CORE) :]] = digest
        elif name.startswith(ADAPTER):
            groups["adapter"][name[len(ADAPTER) :]] = digest
        elif name != GATEWAY:
            groups["host"][name] = digest
    _match("Fixed entry", digests.get(ADAPTER + ENTRY), PINS["entry"])
    _match("Gateway", digests.get(GATEWAY), PINS["gateway"])
    for label, members in groups.items():
        _match(label, _sha(_lines(members)), PINS[label])


def _build_info():
    return {
        "format": 1,
        "target": "unreal-4.18-win64",
        "purpose": "local-reconstruction",
        "redistribution_approved": False,
        "host": "dcc-mcp-unreal v0.2.10 windows-X64",
        "host_declared_license": "MIT",
        "host_manifest_sha256": HOST_SUMS,
        "python": "CPython 3.10.9+20221220 x86_64-pc-windows-msvc shared-pgo",
        "python_metadata_sha256": PYTHON_INFO,
        "core": "dcc-mcp-core 0.22.5 cp38-abi3-win_amd64",
        "core_metadata_sha256": CORE_METADATA,
        "gateway": "dcc-mcp-server v0.22.5 windows-x86_64",
        "adapter": "dcc-mcp-unreal 0.3.20 with local UE 4.18 changes",
        "adapter_base_commit": "7627ff012a8aa0e12ecfc57b7af70319ad6ead77",
        "adapter_local_changes": ["native_discovery.py", "server.py"],
        "entry_commit": "b0fdebb7124286898195a2ec2f3618fc5fc44139",
        "sha256": dict(PINS),
        "release_blockers": [
            "Confirm the original host licensing and complete PyOxidizer dependency notices",
            "Confirm the VC runtime redistribution terms and vendored pkg_resources notices",
            "Check the matching standalone Gateway release notices",
            "Review the local adapter changes and verify provenance before redistribution",
        ],
    }


def _info_bytes():
    return (json.dumps(_build_info(), indent=2, sort_keys=True) + "\n").encode()


def verify(root):
    """Check all installed bytes against this profile, including the generated inventory."""
    _directory(root)
    files = {path.relative_to(root).as_posix(): _digest(path) for path in _walk(root)}
    sums = files.pop(SUMS, None)
    _match("File inventory", sums, _sha(_lines(files)))
    _match("Build information", files.pop(INFO, None), _sha(_info_bytes()))
    _validate(files)
    return _build_info()


def _outside_git(directory):
    if any((parent / ".git").exists() for parent in (directory, *directory.absolute().parents)):
        raise ValueError("Keep the binary output outside Git checkouts")


@contextmanager
def _scratch_directory(parent):
    scratch = tempfile.TemporaryDirectory(dir=parent)
    try:
        yield Path(scratch.name).absolute()
    finally:
        # A Windows image can remain locked briefly after subprocess.run returns.
        # Retry only deletion of our private scratch tree, never the command.
        for delay in (0.05, 0.1, 0.2, 0.4, 0.8, 1.6):
            try:
                scratch.cleanup()
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (32, 33):
                    raise
                time.sleep(delay)
        else:
            scratch.cleanup()


def smoke_versions(root):
    """Run only --version on a separately verified copy. PyOxidizer writes bytecode."""
    if os.name != "nt":
        raise ValueError("The version smoke test needs Windows x64")
    root = root.absolute()
    report = verify(root)
    _outside_git(root.parent)
    with _scratch_directory(root.parent) as isolated:
        stage = isolated / "Native"
        shutil.copytree(root, stage, symlinks=True)
        verify(stage)
        environment = {"SystemRoot": os.environ["SystemRoot"], "WINDIR": os.environ["WINDIR"]}
        environment["PATH"] = str(Path(environment["SystemRoot"]) / "System32")
        for name in (
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "HOME",
            "TEMP",
            "TMP",
            "CUEMESH_HOME",
        ):
            environment[name] = str(isolated)
        expected = {LAUNCHER: "0.3.20", GATEWAY: "dcc-mcp-server 0.22.5"}
        for binary, text in expected.items():
            result = subprocess.run(
                [str(stage / binary), "--version"],
                cwd=isolated,
                env=environment,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=30,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if result.returncode or result.stdout.strip() != text.encode() or result.stderr:
                raise ValueError(f"Unexpected {binary} --version result")
        report["versions"] = expected
        return report


def build_local(inputs, output):
    """Create a new, non-release Native directory without importing any payload."""
    _directory(output.parent)
    _safe_name(output.name)
    if output.exists() or output.is_symlink():
        raise ValueError("Choose a new output directory")
    _outside_git(output.parent)
    for root in (
        inputs.host,
        inputs.python_dist,
        inputs.core,
        inputs.adapter,
        inputs.entry.parent,
        inputs.gateway.parent,
    ):
        _directory(root)
    for root in (inputs.host, inputs.python_dist, inputs.core, inputs.adapter):
        if output.absolute().is_relative_to(root.absolute()):
            raise ValueError("Keep the output separate from the input trees")

    sources = _sources(inputs)
    digests = {name: _digest(source) for name, source in sources.items()}
    _validate(digests)
    sources[INFO] = _info_bytes()
    digests[INFO] = _sha(sources[INFO])
    sources[SUMS] = _lines(digests)
    with _scratch_directory(output.parent) as temp:
        stage = temp / "Native"
        for name, source in sources.items():
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(source, bytes):
                target.write_bytes(source)
            else:
                shutil.copyfile(source, target)
        report = verify(stage)
        if output.exists() or output.is_symlink():
            raise ValueError("Output appeared during staging")
        stage.rename(output)
    return report


def _location(args, error):
    """Name the failed CLI input without printing a local filesystem path."""
    if error.filename:
        failed = Path(error.filename).absolute()
        for key, value in vars(args).items():
            if isinstance(value, Path) and failed.is_relative_to(value.absolute()):
                return "verification tree" if key == "root" else "--" + key.replace("_", "-")
    return "local input or output"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build-local", help="Rebuild a local-only Win64 runtime")
    for flag, help_text in (
        ("host", "Expanded upstream v0.2.10 Win64 standalone, including SHA256SUMS"),
        ("python-dist", "Matching python-build-standalone root containing PYTHON.json"),
        ("core", "Extracted cp38-abi3 Win64 Core 0.22.5 wheel root"),
        ("adapter", "Reviewed adapter snapshot with src, LICENSE and NOTICE"),
        ("entry", "Fixed _standalone_entry.py from the separate sidecar change"),
        ("gateway", "Pinned Win64 dcc-mcp-server executable"),
        ("output", "New directory outside Git, conventionally named Native"),
    ):
        build.add_argument("--" + flag, type=Path, required=True, help=help_text)
    check = commands.add_parser("verify", help="Check an unused reconstruction offline")
    check.add_argument("root", type=Path)
    check.add_argument(
        "--smoke", action="store_true", help="Run only --version in a disposable Win64 copy"
    )
    args = parser.parse_args(argv)
    try:
        if args.command == "verify":
            report = smoke_versions(args.root) if args.smoke else verify(args.root)
        else:
            inputs = Inputs(
                args.host, args.python_dist, args.core, args.adapter, args.entry, args.gateway
            )
            report = build_local(inputs, args.output)
    except subprocess.TimeoutExpired:
        parser.error("The isolated --version check timed out")
    except OSError as exc:
        parser.error(f"Missing or inaccessible {_location(args, exc)} ({type(exc).__name__})")
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
