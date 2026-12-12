"""Stage or verify an offline, private UE 4.18 sidecar. No pip or network access."""

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import zipfile
from pathlib import Path

ENTRY = "dcc_mcp_unreal_sidecar.py"
SERVER = "dcc-mcp-server.exe"
CORE = "dcc_mcp_core-0.22.5-cp38-abi3-win_amd64.whl"
ADAPTER = "dcc_mcp_unreal-0.3.20-py3-none-any.whl"
REVISION = "7f440b7e88c27399c6f041ef393a801bb7466325"
CORE_SHA256 = "373a4e4d4ae0ba61db92ba57e580d8d4cd6296812ef23d01b7944b46dcc2417b"
SERVER_SHA256 = "6be59db71ca47f80dbd0017f21c72b4c9b1d01495377fd035bed79801f8ba249"
# Pin every uncompressed member of the PR wheel, including its metadata and RECORD.
# ZIP compression, member order and local file modes can differ across build hosts.
ADAPTER_TREE = "494f65fc0c02e0e567bf89345d48236c84317dbc6aab223cbb09f1f49fb34707"
PYTHON_TREE = "e7fa535c83ad5b0b7c983865f87f0f9cb42057dadba44ba5f1054b1015cec300"
EXCLUDED = ("dcc_mcp_unreal/_plugin/", "dcc_mcp_unreal/skills/")
RESERVED = re.compile(r"(?:con|prn|nul|aux|com[0-9]|lpt[0-9])(?:\.|$)", re.I)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _tree(digests):
    return _sha("".join(f"{digests[k]}  {k}\n" for k in sorted(digests)).encode())


def _check(actual, expected, label):
    if actual != expected:
        raise ValueError(f"{label} SHA-256 mismatch")


def _attributes(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("Sidecar paths must not contain links or reparse points")
    return info


def _directory(path):
    path = path.absolute()
    if ".." in path.parts:
        raise ValueError("Use direct paths without parent traversal")
    for part in (*reversed(path.parents), path):
        if not stat.S_ISDIR(_attributes(part).st_mode):
            raise ValueError("Expected a directory")


def _regular(path, limit):
    info = _attributes(path)
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise ValueError("Expected a bounded regular file")
    return path


def _file_sha(path):
    with _regular(path, 80 * 1024 * 1024).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _entry():
    source = Path(__file__).with_name(ENTRY)
    return _regular(source, 32 * 1024).read_bytes().replace(b"\r\n", b"\n")


def _safe_name(name):
    if len(name) > 220 or any(
        not re.fullmatch(r"[A-Za-z0-9_.+-]+", part) or part.endswith(".") or RESERVED.match(part)
        for part in name.split("/")
    ):
        raise ValueError("Invalid Windows wheel path")


def _members(wheel, filename):
    """Validate this fixed purelib/platlib layout before writing any member."""
    package, version, _ = filename.split("-", 2)
    prefixes = (package + "/", f"{package}-{version}.dist-info/")
    seen = set()
    members = wheel.infolist()
    if len(members) > 512 or sum(item.file_size for item in members) > 96 * 1024 * 1024:
        raise ValueError("Wheel exceeds size or member limit")
    for item in members:
        name = item.filename
        _safe_name(name)
        if (
            name != item.orig_filename
            or name.casefold() in seen
            or not name.startswith(prefixes)
            or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
            or item.flag_bits & 1
            or name.lower().endswith((".pth", ".pyc", ".exe", ".dll"))
        ):
            raise ValueError("Unexpected or duplicate wheel member")
        seen.add(name.casefold())
    return members


def _unpack(path, destination):
    raw = _regular(path, 32 * 1024 * 1024).read_bytes()
    if path.name == CORE:
        _check(_sha(raw), CORE_SHA256, "Core wheel")
    with zipfile.ZipFile(io.BytesIO(raw)) as wheel:
        members = _members(wheel, path.name)
        if path.name == ADAPTER:
            digests = {member.filename: _sha(wheel.read(member)) for member in members}
            _check(_tree(digests), ADAPTER_TREE, "Unreal adapter wheel")
        for member in members:
            name = member.filename
            if name.startswith(EXCLUDED):
                continue
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as output:
                if path.name == ADAPTER and name.endswith(".dist-info/RECORD"):
                    # Preserve the wheel's hashes and drop only the omitted editor files.
                    omit = tuple(prefix.encode() for prefix in EXCLUDED)
                    for row in wheel.read(member).splitlines(keepends=True):
                        if not row.startswith(omit):
                            output.write(row)
                else:
                    with wheel.open(member) as source:
                        shutil.copyfileobj(source, output, 1024 * 1024)


def _files(root):
    for child in root.iterdir():
        if stat.S_ISDIR(_attributes(child).st_mode):
            yield from _files(child)
        else:
            yield child


def verify(root):
    """Use the trusted checkout's pins and entry, without importing the installation."""
    _directory(root)
    if {p.name for p in root.iterdir()} != {ENTRY, SERVER, "python"}:
        raise ValueError("Expected a dedicated sidecar directory")
    entry_sha = _sha(_entry())
    _check(_file_sha(root / ENTRY), entry_sha, "Sidecar entry")
    _check(_file_sha(root / SERVER), SERVER_SHA256, "Gateway")
    packages = root / "python"
    _directory(packages)
    files = {}
    for file in _files(packages):
        name = file.relative_to(packages).as_posix()
        _safe_name(name)
        files[name] = _file_sha(file)
    _check(_tree(files), PYTHON_TREE, "Private Python installation")
    return {
        "adapter_commit": REVISION,
        "adapter_wheel": ADAPTER,
        "adapter_tree_sha256": ADAPTER_TREE,
        "core_wheel": CORE,
        "core_wheel_sha256": CORE_SHA256,
        "entry_sha256": entry_sha,
        "gateway_sha256": SERVER_SHA256,
        "python_sha256": PYTHON_TREE,
        "python_files": len(files),
    }


def stage(wheelhouse, gateway, output):
    """Install exactly two reviewed wheels into a fresh directory outside Git."""
    _directory(wheelhouse)
    _directory(gateway.parent)
    _directory(output.parent)
    if output.exists() or output.is_symlink():
        raise ValueError("Choose a new sidecar directory")
    if output.absolute().is_relative_to(wheelhouse.absolute()):
        raise ValueError("Keep the installation outside the wheelhouse")
    for ancestor in output.absolute().parents:
        if (ancestor / ".git").exists() or (ancestor / "pyvenv.cfg").exists():
            raise ValueError("Keep the sidecar outside Git and virtual environments")
        if (
            ancestor.name.casefold() in ("site-packages", "dist-packages")
            or ancestor in (Path(sys.prefix), Path(sys.base_prefix))
            or (ancestor / "python.exe").exists()
        ):
            raise ValueError("Keep the sidecar outside Python installations")
    _check(_file_sha(gateway), SERVER_SHA256, "Gateway")
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        root = Path(temp) / "sidecar"
        root.mkdir(mode=0o700)
        (root / ENTRY).write_bytes(_entry())
        shutil.copyfile(gateway, root / SERVER)
        for wheel in (CORE, ADAPTER):
            _unpack(wheelhouse / wheel, root / "python")
        result = verify(root)
        if os.path.lexists(output):
            raise ValueError("Output appeared during staging")
        root.rename(output)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("stage", help="Create an offline private installation")
    build.add_argument("--wheelhouse", required=True, type=Path)
    build.add_argument("--gateway", required=True, type=Path, help="Win64 Gateway v0.22.5")
    build.add_argument("--output", required=True, type=Path)
    check = commands.add_parser("verify", help="Verify a staged tree without running it")
    check.add_argument("root", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "stage":
            report = stage(args.wheelhouse, args.gateway, args.output)
        else:
            report = verify(args.root)
    except (ValueError, zipfile.BadZipFile, NotImplementedError) as error:
        parser.error(str(error))
    except OSError as error:
        name = Path(error.filename).name if error.filename else None
        component = name if name in (CORE, ADAPTER, ENTRY, SERVER) else "sidecar input or output"
        parser.error(f"Missing or inaccessible {component} ({type(error).__name__})")
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
