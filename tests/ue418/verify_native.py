"""Run in an x64 MSVC developer shell. Only the temporary mock DLL is loaded."""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
try:
    from loopback_test import verify_loopback
    from ue418_assistant_test import _web, fixture, fixture_release, installer, make_package
finally:
    del sys.path[:2]


def compile_module(root, private, compiler):
    """Compile temporary objects with installed 4.18 headers, without UBT or linking Unreal."""
    engine = root / "Engine"
    version = json.loads((engine / "Build/Build.version").read_text(encoding="utf-8-sig"))
    if (version["MajorVersion"], version["MinorVersion"]) != (4, 18):
        raise ValueError("Expected UE 4.18")
    source = engine / "Source"
    includes = [source, source / "Runtime/Launch/Public", private.parent / "Public"]
    for module in ("Core", "Projects", "Json"):
        public = source / "Runtime" / module / "Public"
        includes.append(public)
        includes.extend(path for path in public.iterdir() if path.is_dir())
    defines = ("WIN32=1", "PLATFORM_WINDOWS=1", "WINVER=0x0601", "_WIN32_WINNT=0x0601",
               "UNICODE", "_UNICODE", "UE_BUILD_DEVELOPMENT=1", "WITH_EDITOR=1",
               "WITH_EDITORONLY_DATA=1", "WITH_ENGINE=1", "WITH_COREUOBJECT=1",
               "WITH_UNREAL_DEVELOPER_TOOLS=1", "WITH_PLUGIN_SUPPORT=1", "UE_BUILD_MINIMAL=0",
               "IS_MONOLITHIC=0", "IS_PROGRAM=0", "UE_EDITOR=1", "UE_GAME=0", "UE_SERVER=0",
               "CORE_API=__declspec(dllimport)", "PROJECTS_API=__declspec(dllimport)",
               "JSON_API=__declspec(dllimport)", "WITH_SERVER_CODE=1")
    subprocess.run([*compiler, "/c", "/bigobj", "/MD", "/GR-", "/D_HAS_EXCEPTIONS=0",
                    *("/I" + str(path) for path in includes),
                    *("/D" + value for value in defines), str(private / (installer.PLUGIN + ".cpp")),
                    str(HERE / "registration_owner.cpp")],
                   cwd=private, check=True, timeout=30)
    print(f"Compiled consumer and provider objects with UE 4.18.{version['PatchVersion']} headers.")


def verify(auroraview_root, engine_root, adapter_root=None, archive=None, no_listen=False):
    compiler = ["cl.exe", "/nologo", "/std:c++14", "/W4"]
    with tempfile.TemporaryDirectory() as directory:
        temp = Path(directory)
        runtime = temp / installer.DLL.name
        subprocess.run([*compiler, "/EHsc", "/LD", "/MT", "/I" + str(auroraview_root / "bindings/c/include"),
                        str(HERE / "mock_ffi.cpp"), "/Fe:" + str(runtime)],
                       cwd=temp, check=True, timeout=30)
        if archive is None:
            archive, _ = make_package(temp, fixture())
            release = fixture_release(archive)
        else:
            release = _web.web_release(archive)
        output = temp / "plugin with spaces" / installer.PLUGIN
        output.parent.mkdir()
        with patch.dict(_web._RELEASES, {archive.name: release}):
            installer.stage(archive, release, auroraview_root, runtime, output, adapter_root)
            _, files, _ = _web.verify_release(archive, release)
        private = output / installer.MODULE / "Private"
        if engine_root:
            compile_module(engine_root, private, compiler)
        exe = temp / "companion_test.exe"
        subprocess.run([*compiler, "/EHsc", "/MT", "/I" + str(private), str(HERE / "companion_test.cpp"),
                        "bcrypt.lib", "/Fe:" + str(exe)], cwd=temp, check=True, timeout=30)
        result = subprocess.run([str(exe), str(output)], cwd=temp, stdout=subprocess.PIPE,
                                check=True, timeout=10)
        configs = [json.loads(line) for line in result.stdout.splitlines()]
        expected = {"kind": "assets", "value": (output / installer.WEB / "index.html").as_posix()}
        offline = {"content": expected, "title": "Unreal Assistant (offline)", "width": 440,
                   "height": 600, "dev_tools": False, "bindings": [], "events": []}
        if adapter_root:
            fixed = configs.pop()
            assert fixed["content"]["kind"] == "fixed_assets"
            assert fixed["content"]["value"]["entry"] == (output / installer.WEB / installer.PANEL).as_posix()
            resources = {"host.js", installer.BRIDGE, *(n for n in files if n.startswith("assets/"))}
            assert sorted(fixed["content"]["value"]["resources"]) == sorted(resources)
            assert fixed["bindings"] == ["assistant.identity", "assistant.read", "assistant.progress", "assistant.dispatch",
                                         "assistant.workspace", "assistant.dictation"]
            assert fixed["title"] == "DCC Buddy for Unreal"
            assert not fixed["dev_tools"] and not fixed["events"]
        if configs != [offline] * 5:
            raise AssertionError("Expected five strictly offline packaged client opens")
        print("UE 4.18 mock ABI lifecycle passed. No renderer or editor was run.")
        if no_listen:
            return
        probe = temp / "probe_test.exe"
        subprocess.run([*compiler, "/EHsc", "/MT", "/I" + str(private), str(HERE / "probe_test.cpp"),
                        "winhttp.lib", "/Fe:" + str(probe)], cwd=temp, check=True, timeout=30)
        verify_loopback(probe, temp)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--auroraview-root", type=Path, required=True)
    parser.add_argument("--engine-root", type=Path)
    parser.add_argument("--dcc-mcp-unreal-root", type=Path)
    parser.add_argument("--archive", type=Path, help="Use a reviewed web ZIP instead of the fixture.")
    parser.add_argument("--no-listen", action="store_true", help="Skip the TCP transport tests.")
    args = parser.parse_args()
    verify(args.auroraview_root.resolve(), args.engine_root.resolve() if args.engine_root else None,
           args.dcc_mcp_unreal_root, args.archive, args.no_listen)
