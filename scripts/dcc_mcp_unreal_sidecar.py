"""DCC Buddy's external CPython entry for the Unreal native sidecar."""

import hashlib
import os
import stat
import sys
import sysconfig
from pathlib import Path

_GATEWAY = "6be59db71ca47f80dbd0017f21c72b4c9b1d01495377fd035bed79801f8ba249"
_PACKAGES = "e7fa535c83ad5b0b7c983865f87f0f9cb42057dadba44ba5f1054b1015cec300"


def require_isolated_python():
    exe = Path(sys.executable)
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        raise RuntimeError("Start the Unreal sidecar with python.exe -I -B -S")
    if (
        sys.implementation.name != "cpython"
        or sys.version_info[:2] != (3, 12)
        or sysconfig.get_platform() != "win-amd64"
        or not exe.is_absolute()
        or exe.name.lower() != "python.exe"
        or exe.is_symlink()
        or exe.parent.is_junction()
        or any(part.lower() == "windowsapps" for part in exe.parts)
        or sys.prefix != sys.base_prefix
        or exe != Path(sys._base_executable)
        or any((folder / "pyvenv.cfg").exists() for folder in (exe.parent, exe.parent.parent))
        or not (exe.parent / "python312.dll").is_file()
    ):
        raise RuntimeError("Use a native CPython 3.12 x64 installation on Windows")


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _inventory(root, prefix=""):
    with os.scandir(root) as entries:
        for entry in entries:
            info = entry.stat(follow_symlinks=False)
            if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise RuntimeError("Linked sidecar files are not supported")
            name = prefix + entry.name
            if stat.S_ISDIR(info.st_mode):
                yield from _inventory(entry.path, name + "/")
            elif stat.S_ISREG(info.st_mode):
                yield name, _digest(Path(entry.path))
            else:
                raise RuntimeError("Unexpected file in the private runtime")


def _check_runtime(root):
    # The upstream launcher also looks next to sys.executable. Never reach
    # that fallback when the private Gateway is missing or has been replaced.
    gateway = root / "dcc-mcp-server.exe"
    if gateway.is_symlink() or not gateway.is_file() or _digest(gateway) != _GATEWAY:
        raise RuntimeError("The private Unreal Gateway is missing or has changed")
    packages = root / "python"
    if packages.is_symlink() or packages.is_junction() or not packages.is_dir():
        raise RuntimeError("Missing private Unreal packages")
    rows = "".join(f"{digest}  {name}\n" for name, digest in sorted(_inventory(packages)))
    if hashlib.sha256(rows.encode()).hexdigest() != _PACKAGES:
        raise RuntimeError("The private Unreal wheel contents have changed")
    return packages


def main():
    require_isolated_python()
    script = Path(sys.argv[0])
    if (
        not script.is_absolute()
        or script != Path(__file__)
        or script.is_symlink()
        or script.parent.is_junction()
    ):
        raise RuntimeError("Use the absolute path of dcc_mcp_unreal_sidecar.py")
    packages = _check_runtime(script.parent)
    sys.path.insert(0, str(packages))
    from dcc_mcp_unreal._standalone_entry import main as standalone_main

    # Keep sys.argv[0] pointing to this script, adjacent to the verified server.
    return standalone_main()


if __name__ == "__main__":
    raise SystemExit(main())
