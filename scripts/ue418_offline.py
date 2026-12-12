"""Recompile one Win64 module using trusted, matching UBT 4.18.3 build inputs."""

import json
import os
import subprocess
from pathlib import Path

from native_inputs import BuildError, validate_win64_dll

_BUILD = Path("Intermediate/Build/Win64/UE4Editor/Development")
_BIN = Path("Binaries/Win64")


def _read(path):
    return path.read_text(encoding="utf-8-sig")


def _run(tool, flags, work):
    response = work / (tool + ".rsp")
    response.write_text("\n".join(flags) + "\n", encoding="utf-16")
    env = {k: v for k, v in os.environ.items() if k.upper() not in {"CL", "_CL_", "LINK", "_LINK_"}}
    subprocess.run([tool + ".exe", "@" + str(response)], cwd=work, env=env, check=True, timeout=180)


def build_module(staged, previous, engine_root):
    """Reuse only the prior build's definitions and flags. All writes stay in staging."""
    staged, previous = staged.resolve(), previous.resolve()
    engine = engine_root.resolve() / "Engine"
    version = json.loads(_read(engine / "Build/Build.version"))
    if tuple(version[key] for key in ("MajorVersion", "MinorVersion", "PatchVersion")) != (
        4,
        18,
        3,
    ):
        raise BuildError("The offline module build requires UE 4.18.3")
    plugin = staged.name
    dll = f"UE4Editor-{plugin}.dll"
    source = Path("Source") / plugin
    rules = source / (plugin + ".Build.cs")
    if _read(staged / rules) != _read(previous / rules):
        raise BuildError("Changed module rules require a fresh UBT build")
    build_id = json.loads(_read(engine / _BIN / "UE4Editor.modules"))["BuildId"]
    modules = {"BuildId": build_id, "Modules": {plugin: dll}}
    if not build_id or json.loads(_read(previous / _BIN / "UE4Editor.modules")) != modules:
        raise BuildError("The UBT plugin and installed editor build IDs must match")

    work = staged.parent / "compile"
    work.mkdir()
    generated = previous / _BUILD / plugin
    unity = f"Module.{plugin}.cpp"
    definitions = f"Definitions.{plugin}.h"
    (work / definitions).write_text(_read(generated / definitions), encoding="utf-8")
    # Generate the unity source from the new staging tree, never from old objects.
    sources = sorted((staged / source / "Private").glob("*.cpp"))
    if [p.name for p in sources] != ["AssistantMenu.cpp", "AssistantSession.cpp", plugin + ".cpp"]:
        raise BuildError("Expected a complete native-owner module")
    (work / unity).write_text(
        "".join(f'#include "{path.as_posix()}"\n' for path in sources), encoding="utf-8"
    )
    obj = work / (unity + ".obj")
    flags = []
    for line in _read(generated / (unity + ".obj.response")).splitlines():
        if line.startswith("/I "):
            path = Path(line[3:].strip('"'))
            if path.is_relative_to(previous):
                path = staged / path.relative_to(previous)
            elif not path.is_relative_to(engine):
                raise BuildError("Unexpected UBT include root")
            flags.append(f'/I"{path}"')
        elif line.startswith(("/FI", "/Yu", "/Fp")):
            path = Path(line[3:].strip('"'))
            if path == generated / definitions:
                path = work / definitions
            elif not path.is_relative_to(engine / _BUILD):
                raise BuildError("Incompatible UBT precompiled header")
            flags.append(f'{line[:3]}"{path}"')
        elif line.startswith(("/Fo", '"', "/errorReport:")):
            continue
        elif line and line.startswith("/") and not any(c in line for c in ('"', "@", "\\", "..")):
            flags.append(line)
        elif line:
            raise BuildError("Unexpected UBT compiler response")
    _run("cl", [*flags, "/errorReport:none", f'"{work / unity}"', f'/Fo"{obj}"'], work)

    binary = staged / _BIN / dll
    binary.parent.mkdir(parents=True)
    flags = []
    for line in _read(previous / _BUILD / (dll + ".response")).splitlines():
        if line.startswith(("/OUT:", "/IMPLIB:", "/PDB:", "/errorReport:")):
            continue
        if line.startswith('"'):
            path = Path(line.strip('"'))
            if path == generated / obj.name:
                flags.append(f'"{obj}"')
                continue
            if path.parent != Path(".") and not path.is_relative_to(engine / _BUILD):
                raise BuildError("Unexpected UBT link input")
        elif not line.startswith("/") or "\\" in line or "@" in line:
            raise BuildError("Unexpected UBT linker response")
        flags.append(line)
    _run(
        "link",
        [
            *flags,
            "/errorReport:none",
            f'/OUT:"{binary}"',
            f'/IMPLIB:"{work / "module.lib"}"',
            f'/PDB:"{work / "module.pdb"}"',
        ],
        work,
    )
    validate_win64_dll(binary)
    (binary.parent / "UE4Editor.modules").write_text(
        json.dumps(modules, indent=2), encoding="utf-8"
    )
