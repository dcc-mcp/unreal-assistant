"""Offline contracts and an opt-in loopback-only discovery check for a real installation."""

import hashlib
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import chdir
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    import dcc_mcp_unreal_sidecar as entry
    import stage_python_sidecar as builder


def sha(data):
    return hashlib.sha256(data).hexdigest()


def tree(files):
    return sha(b"".join(f"{sha(data)}  {name}\n".encode() for name, data in sorted(files.items())))


def wheel(path, files):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)


class StageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "Private sidecar"
        self.wheels = self.root / "wheelhouse"
        self.wheels.mkdir()
        self.gateway = self.root / "supplied.exe"
        self.gateway.write_bytes(b"test gateway")
        self.core = self.wheels / builder.CORE
        self.adapter = self.wheels / builder.ADAPTER
        core_files = {
            "dcc_mcp_core/__init__.py": b"# core",
            "dcc_mcp_core/_core.pyd": b"test core",
            "dcc_mcp_core-0.22.5.dist-info/licenses/LICENSE": b"core license",
        }
        self.record = "dcc_mcp_unreal-0.3.20.dist-info/RECORD"
        kept = b"dcc_mcp_unreal/__init__.py,,\n"
        self.adapter_files = {
            "dcc_mcp_unreal/__init__.py": b"# adapter",
            "dcc_mcp_unreal/_standalone_entry.py": b"# reviewed entry",
            "dcc_mcp_unreal/native_discovery.py": b"# native skills",
            "dcc_mcp_unreal-0.3.20.dist-info/licenses/NOTICE": b"adapter notice",
            self.record: kept,
        }
        self.expected = {**core_files, **self.adapter_files}
        self.adapter_files.update(
            {
                "dcc_mcp_unreal/_plugin/DccMcpUnreal.uplugin": b"editor only",
                "dcc_mcp_unreal/skills/example/tools.yaml": b"editor examples",
                self.record: kept + b"dcc_mcp_unreal/skills/example/tools.yaml,,\n",
            }
        )
        wheel(self.core, core_files)
        wheel(self.adapter, self.adapter_files)
        self.enterContext(
            patch.multiple(
                builder,
                SERVER_SHA256=sha(self.gateway.read_bytes()),
                CORE_SHA256=sha(self.core.read_bytes()),
                ADAPTER_TREE=tree(self.adapter_files),
                PYTHON_TREE=tree(self.expected),
            )
        )

    def stage(self):
        return builder.stage(self.wheels, self.gateway, self.out)

    def test_only_the_verified_private_tree_is_written(self):
        (self.wheels / "other.whl").write_bytes(b"ignored")
        with patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected installer")):
            report = self.stage()
            self.assertEqual(report, builder.verify(self.out))
        files = {
            p.relative_to(self.out).as_posix(): p.read_bytes()
            for p in self.out.rglob("*")
            if p.is_file()
        }
        self.assertEqual(files.pop(builder.SERVER), self.gateway.read_bytes())
        self.assertEqual(
            files.pop(builder.ENTRY), (SCRIPTS / builder.ENTRY).read_bytes().replace(b"\r\n", b"\n")
        )
        self.assertEqual(files, {"python/" + name: data for name, data in self.expected.items()})
        self.assertNotIn(str(self.root), json.dumps(report))
        with self.assertRaises(ValueError):
            self.stage()
        self.assertEqual(builder.verify(self.out), report)

    def test_missing_or_unconfirmed_binary_inputs_fail_closed(self):
        for path in (self.core, self.gateway, self.adapter):
            with self.subTest(input=path.name):
                original = path.read_bytes()
                path.unlink()
                with self.assertRaises(FileNotFoundError):
                    self.stage()
                path.write_bytes(b"incorrect")
                with self.assertRaises((ValueError, zipfile.BadZipFile)):
                    self.stage()
                self.assertFalse(self.out.exists())
                path.write_bytes(original)

    def test_same_version_is_not_sufficient_for_discovery_or_duplicate_launch_fix(self):
        for name in (
            "dcc_mcp_unreal/_standalone_entry.py",
            "dcc_mcp_unreal/native_discovery.py",
            "dcc_mcp_unreal/skills/example/tools.yaml",
        ):
            with self.subTest(module=name):
                wheel(self.adapter, {**self.adapter_files, name: b"another build"})
                with self.assertRaisesRegex(ValueError, "adapter wheel"):
                    self.stage()
                self.assertFalse(self.out.exists())

    def test_wheel_paths_and_symlinks_cannot_escape_or_shadow_imports(self):
        for name in (
            "../escape",
            "dcc_mcp_unreal/../escape",
            "sitecustomize.py",
            "dcc_mcp_unreal/CON.py",
            "dcc_mcp_unreal/module:stream",
            "dcc_mcp_unreal/__INIT__.py",
            "dcc_mcp_unreal/user.pth",
        ):
            with self.subTest(name=name):
                wheel(self.adapter, {**self.adapter_files, name: b"unexpected"})
                with self.assertRaises(ValueError):
                    self.stage()
        link = zipfile.ZipInfo("dcc_mcp_unreal/linked.py")
        link.external_attr = 0o120777 << 16
        wheel(self.adapter, {link: b"elsewhere"})
        with self.assertRaisesRegex(ValueError, "member"):
            self.stage()
        self.assertFalse((self.root / "escape").exists())
        self.assertFalse(self.out.exists())

    def test_python_and_checkout_locations_are_protected(self):
        for marker in ("pyvenv.cfg", "python.exe", ".git", "site-packages"):
            folder = self.root / marker.replace(".", "-")
            folder.mkdir(exist_ok=True)
            if marker == "site-packages":
                folder = self.root / marker
            else:
                (folder / marker).touch()
            with self.subTest(marker=marker), self.assertRaises(ValueError):
                builder.stage(self.wheels, self.gateway, folder / "sidecar")
            self.assertFalse((folder / "sidecar").exists())

    def test_changed_or_added_files_fail_independent_verification(self):
        self.stage()
        for name in (
            builder.ENTRY,
            builder.SERVER,
            "python/dcc_mcp_core/_core.pyd",
            "python/dcc_mcp_unreal/other.py",
            "python/sitecustomize.py",
            "extra.dll",
        ):
            with self.subTest(name=name):
                file = self.out / name
                original = file.read_bytes() if file.exists() else None
                file.write_bytes(b"changed")
                with self.assertRaises(ValueError):
                    builder.verify(self.out)
                if original is None:
                    file.unlink()
                else:
                    file.write_bytes(original)

    def test_staged_gateway_is_checked_again_before_publication(self):
        before = set(self.root.iterdir())
        with patch.object(
            shutil, "copyfile", side_effect=lambda src, dst: dst.write_bytes(b"race")
        ):
            with self.assertRaisesRegex(ValueError, "Gateway"):
                self.stage()
        self.assertEqual(set(self.root.iterdir()), before)


class EntryTests(unittest.TestCase):
    def test_launcher_and_installer_share_the_same_pins(self):
        self.assertEqual(entry._PACKAGES, builder.PYTHON_TREE)
        self.assertEqual(entry._GATEWAY, builder.SERVER_SHA256)

    def test_exact_argv_and_exit_status_reach_only_the_official_main(self):
        original = [str(SCRIPTS / builder.ENTRY), "sidecar", "--dcc", "unreal", "--port", "0"]
        invoke = Mock(return_value=17)
        official = SimpleNamespace(main=invoke)
        with (
            patch.object(entry, "require_isolated_python"),
            patch.object(entry, "_check_runtime", return_value=SCRIPTS / "python"),
            patch.object(Path, "is_junction", return_value=False, create=True),
            patch.object(sys, "path", sys.path.copy()),
            patch.object(sys, "argv", original.copy()),
            patch.dict(sys.modules, {"dcc_mcp_unreal._standalone_entry": official}),
        ):
            argv = sys.argv
            self.assertEqual(entry.main(), 17)
            invoke.assert_called_once_with()
            self.assertIs(sys.argv, argv)
            self.assertEqual(argv, original)
            self.assertEqual(sys.path[0], str(SCRIPTS / "python"))

    def test_missing_or_replaced_gateway_cannot_fall_back_to_the_interpreter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(RuntimeError, "Gateway"):
                entry._check_runtime(root)
            (root / builder.SERVER).write_bytes(b"wrong")
            with self.assertRaisesRegex(RuntimeError, "Gateway"):
                entry._check_runtime(root)

    def test_isolation_flags_and_real_interpreter_are_required(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "base"
            root.mkdir()
            exe = root / "python.exe"
            (root / "python312.dll").touch()
            runtime = SimpleNamespace(
                executable=str(exe),
                _base_executable=str(exe),
                prefix=str(root),
                base_prefix=str(root),
                flags=SimpleNamespace(isolated=1, no_site=1),
                dont_write_bytecode=True,
                version_info=(3, 12),
                implementation=SimpleNamespace(name="cpython"),
            )
            with (
                patch.object(entry, "sys", runtime),
                patch.object(entry.sysconfig, "get_platform", return_value="win-amd64"),
                patch.object(Path, "is_junction", return_value=False, create=True),
            ):
                entry.require_isolated_python()
                for field, bad in (
                    ("executable", str(root / "pip.exe")),
                    ("prefix", "venv"),
                    ("_base_executable", str(root / "other.exe")),
                    ("dont_write_bytecode", False),
                    ("version_info", (3, 11)),
                    ("flags", SimpleNamespace(isolated=0, no_site=1)),
                    ("flags", SimpleNamespace(isolated=1, no_site=0)),
                ):
                    with patch.object(runtime, field, bad), self.assertRaises(RuntimeError):
                        entry.require_isolated_python()
                (root / "pyvenv.cfg").touch()
                with self.assertRaises(RuntimeError):
                    entry.require_isolated_python()


def _probe_environment(work):
    environment = {
        key: os.environ[key] for key in ("SystemRoot", "WINDIR", "PROCESSOR_ARCHITECTURE")
    }
    environment["PATH"] = str(Path(environment["SystemRoot"]) / "System32")
    for name in (
        "TEMP",
        "TMP",
        "USERPROFILE",
        "HOME",
        "APPDATA",
        "LOCALAPPDATA",
        "DCC_MCP_HOME",
        "DCC_MCP_REGISTRY_DIR",
        "DCC_MCP_LOG_DIR",
        "DCC_MCP_MARKETPLACE_INSTALL_ROOT",
    ):
        (work / name).mkdir()
        environment[name] = str(work / name)
    environment.update(
        DCC_MCP_GATEWAY_PORT="0",
        DCC_MCP_GATEWAY_HOST="127.0.0.1",
        DCC_MCP_GATEWAY_REMOTE_PORT="0",
        DCC_MCP_GATEWAY_REMOTE_HOST="127.0.0.1",
        DCC_MCP_NO_ADMIN="true",
        DCC_MCP_DISABLE_ACCUMULATED_SKILLS="1",
        DCC_MCP_DISABLE_DEFAULT_SKILL_PATHS="1",
        DCC_MCP_DISABLE_FILE_LOGGING="1",
        DCC_MCP_DISABLE_JOB_PERSISTENCE="1",
        DCC_MCP_DISABLE_TELEMETRY="1",
        DCC_MCP_CHECKPOINT_IN_MEMORY="1",
        DCC_MCP_CORE_VERSION_CHECK="0",
        DCC_MCP_MARKETPLACE_OFFLINE="1",
        DCC_BUDDY_DISABLE="1",
        RUST_LOG="warn",
    )
    return environment


def _post(endpoint, headers, method, params, number=None):
    request = {"jsonrpc": "2.0", "method": method, "params": params}
    if number is not None:
        request["id"] = number
    connection = http.client.HTTPConnection("127.0.0.1", endpoint.port, timeout=8)
    try:
        connection.request("POST", endpoint.path, json.dumps(request), headers)
        response = connection.getresponse()
        if response.status not in (200, 202, 204):
            raise RuntimeError(f"{method} returned HTTP {response.status}")
        session = response.getheader("Mcp-Session-Id")
        if session:
            headers["Mcp-Session-Id"] = session
        if number is None:
            return
        if "event-stream" in response.getheader("Content-Type", ""):
            for line in response:
                if line.startswith(b"data:"):
                    reply = json.loads(line[5:])
                    if reply.get("id") == number:
                        break
            else:
                raise RuntimeError(f"Missing {method} response")
        else:
            reply = json.loads(response.read())
        if reply.get("id") != number or "result" not in reply:
            raise RuntimeError(f"Unexpected {method} response")
        return reply["result"]
    finally:
        connection.close()


def _catalog(address):
    endpoint = urlsplit(address)
    if endpoint.scheme != "http" or endpoint.hostname != "127.0.0.1" or not endpoint.port:
        raise RuntimeError("Discovery must use IPv4 loopback")
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    init = _post(
        endpoint,
        headers,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "unreal-sidecar-check", "version": "1"},
        },
        1,
    )
    headers["MCP-Protocol-Version"] = init["protocolVersion"]
    _post(endpoint, headers, "notifications/initialized", {})
    expected = {
        "unreal-actors": {
            "list_actors",
            "spawn_actor",
            "delete_actor",
            "get_actor_transform",
            "set_actor_transform",
        },
        "unreal-assets": {"list_assets", "create_blueprint"},
        "unreal-blueprints": {
            "create_blueprint_class",
            "add_component_to_blueprint",
            "compile_blueprint",
        },
        "unreal-level": {"get_level_info", "save_level"},
    }
    for number, (skill, names) in enumerate(expected.items(), 2):
        reply = _post(
            endpoint,
            headers,
            "tools/call",
            {
                "name": "load_skill",
                "arguments": {"skill_name": skill},
            },
            number,
        )
        if reply.get("isError"):
            raise RuntimeError(f"Discovery failed for {skill}")
        result = json.loads(reply["content"][0]["text"])
        tools = {skill.replace("-", "_") + "__" + name for name in names}
        if not result["loaded"] or result["partial"] or set(result["registered_tools"]) != tools:
            raise RuntimeError(f"Unexpected native tools for {skill}")
    return {skill: len(names) for skill, names in expected.items()}


def probe(root):
    """Use the official discovery context only. Never dispatch an Unreal action."""
    entry.require_isolated_python()
    builder.verify(root)
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        with (
            chdir(work),
            patch.dict(os.environ, _probe_environment(work), clear=True),
            patch.object(tempfile, "tempdir", temp),
            patch.object(sys, "path", [str(root / "python"), *sys.path]),
            patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected child")),
        ):
            from dcc_mcp_unreal.native_discovery import native_discovery_server

            with native_discovery_server() as url:
                counts = _catalog(url)
    builder.verify(root)
    print(json.dumps(counts, sort_keys=True))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--discovery":
        probe(Path(sys.argv[2]).absolute())
    else:
        unittest.main()
