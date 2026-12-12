"""Offline UE 4.18 packaging tests. All executables are inert temporary fixtures."""

import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    import build_ue418_launcher as launcher


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inventory(files):
    return b"".join(f"{sha(data)}  {name}\n".encode() for name, data in sorted(files.items()))


def write(root, files):
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def read(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class LauncherTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "Native"
        inputs = self.inputs = launcher.Inputs(
            self.root / "original host",
            self.root / "python",
            self.root / "core",
            self.root / "snapshot",
            self.root / "fix" / launcher.ENTRY,
            self.root / "dcc-mcp-server-windows-x86_64.exe",
        )
        host = {
            launcher.LAUNCHER: b"fixture launcher",
            "python310.dll": b"fixture python",
            "lib/encodings/__init__.py": b"# stdlib",
            "lib/_ssl.pyd": b"fixture extension",
        }
        original = {
            **host,
            launcher.HOST_INFO: b"Version: 0.2.10",
            launcher.GATEWAY: b"stale gateway",
            "lib/dcc_mcp_unreal/_standalone_entry.py": b"old entry",
            "lib/dcc_mcp_core/stale.py": b"old core",
            "lib/__pycache__/stale.pyc": b"cached",
            "lib/pip/old.py": b"pip",
            "lib/dcc_mcp_unreal-0.2.10.dist-info/direct_url.json": b"private location",
        }
        manifest = inventory(original)
        write(inputs.host, {**original, "SHA256SUMS": manifest, "lib/local.py": b"unlisted"})
        write(
            inputs.python_dist,
            {
                "PYTHON.json": b"pinned Python metadata",
                "install/python310.dll": host["python310.dll"],
                "install/LICENSE.txt": b"python notice",
            },
        )
        core = {
            "__init__.py": b"# core",
            "_core.pyd": b"fixture ABI3 module",
            "THIRD_PARTY_NOTICES.txt": b"component notices",
            "THIRD_PARTY_LICENSES.txt": b"component terms",
        }
        write(inputs.core / "dcc_mcp_core", {**core, "__pycache__/old.pyc": b"private"})
        meta = {"METADATA": b"Version: 0.22.5", "WHEEL": b"Tag: cp38-abi3-win_amd64"}
        write(
            inputs.core / launcher.CORE_INFO,
            {
                **meta,
                "licenses/LICENSE": b"core terms",
                "licenses/NOTICE": b"core notice",
            },
        )
        write(
            inputs.adapter,
            {
                "src/dcc_mcp_unreal/__version__.py": b"__version__ = '0.3.20'\n",
                "src/dcc_mcp_unreal/skill_runner.py": b"# runner\r\n",
                "src/dcc_mcp_unreal/_standalone_entry.py": b"old entry",
                "src/dcc_mcp_unreal/skills/unused.py": b"excluded",
                "LICENSE": b"adapter terms\n",
                "NOTICE": b"adapter notice",
            },
        )
        write(inputs.entry.parent, {launcher.ENTRY: b"# fixed entry\n"})
        inputs.gateway.write_bytes(b"fixture gateway")
        adapter = {
            "__version__.py": b"__version__ = '0.3.20'\r\n",
            "skill_runner.py": b"# runner\n",
            launcher.ENTRY: b"# fixed entry\r\n",
        }
        runtime = {
            **host,
            **{"lib/dcc_mcp_core/" + name: data for name, data in core.items()},
            **{"lib/dcc_mcp_unreal/" + name: data for name, data in adapter.items()},
            "dcc-mcp-server.exe": b"fixture gateway",
        }
        notices = {
            "licenses/python/install/LICENSE.txt": b"python notice",
            "licenses/dcc-mcp-unreal/LICENSE": b"adapter terms\r\n",
            "licenses/dcc-mcp-unreal/NOTICE": b"adapter notice",
            "licenses/dcc-mcp-core/LICENSE": b"core terms",
            "licenses/dcc-mcp-core/NOTICE": b"core notice",
        }
        self.expected = {**runtime, **notices}
        self.enterContext(
            patch.multiple(
                launcher,
                HOST_SUMS=sha(manifest),
                PYTHON_INFO=sha(b"pinned Python metadata"),
                PYTHON_NOTICES=("install/LICENSE.txt",),
                CORE_METADATA=sha(inventory(meta)),
                PINS={
                    "host": sha(inventory(host)),
                    "core": sha(inventory(core)),
                    "gateway": sha(b"fixture gateway"),
                    "adapter": sha(inventory(adapter)),
                    "entry": sha(adapter[launcher.ENTRY]),
                    "runtime": sha(inventory(runtime)),
                    "licenses": sha(inventory(notices)),
                },
            )
        )

    def build(self):
        return launcher.build_local(self.inputs, self.out)

    def test_exact_tree_is_relocatable_reproducible_and_inert(self):
        with patch.object(launcher.subprocess, "run", side_effect=AssertionError("unexpected run")):
            report = self.build()
            self.assertEqual(launcher.verify(self.out), report)
            other = self.root / "Rebuilt"
            launcher.build_local(self.inputs, other)
        self.assertFalse(report["redistribution_approved"])
        self.assertTrue(report["release_blockers"])
        files = read(self.out)
        self.assertEqual(files, read(other))
        self.assertEqual(files.pop("SHA256SUMS"), inventory(files))
        info = files.pop("BUILD-INFO.json")
        self.assertEqual(json.loads(info), report)
        self.assertNotIn(str(self.root).encode(), info)
        self.assertEqual(files, self.expected)
        self.assertEqual(self.inputs.gateway.read_bytes(), b"fixture gateway")

    def test_each_component_and_notice_is_pinned_before_staging(self):
        inputs = self.inputs
        for path in (
            inputs.host / "SHA256SUMS",
            inputs.host / "lib/_ssl.pyd",
            inputs.host / launcher.LAUNCHER,
            inputs.host / launcher.HOST_INFO,
            inputs.python_dist / "PYTHON.json",
            inputs.python_dist / "install/python310.dll",
            inputs.python_dist / "install/LICENSE.txt",
            inputs.core / launcher.CORE_INFO / "WHEEL",
            inputs.core / "dcc_mcp_core/_core.pyd",
            inputs.core / "dcc_mcp_core/THIRD_PARTY_LICENSES.txt",
            inputs.core / launcher.CORE_INFO / "licenses/NOTICE",
            inputs.adapter / "LICENSE",
            inputs.adapter / "src/dcc_mcp_unreal/__version__.py",
            inputs.entry,
            inputs.gateway,
        ):
            with self.subTest(file=path.name):
                original = path.read_bytes()
                try:
                    path.write_bytes(original + b"changed")
                    with self.assertRaisesRegex(ValueError, "SHA-256"):
                        self.build()
                    self.assertFalse(self.out.exists())
                finally:
                    path.write_bytes(original)

    def test_old_entry_is_never_used_when_fix_is_missing_or_replaced(self):
        self.inputs.entry.write_bytes(b"old entry")
        with self.assertRaisesRegex(ValueError, "Fixed entry"):
            self.build()
        self.inputs.entry.unlink()
        with self.assertRaises(FileNotFoundError):
            self.build()
        self.assertFalse(self.out.exists())

    def test_unexpected_adapter_or_core_file_rejects_the_snapshot(self):
        for path in (
            self.inputs.adapter / "src/dcc_mcp_unreal/local.py",
            self.inputs.core / "dcc_mcp_core/profile.json",
        ):
            with self.subTest(name=path.name):
                path.write_bytes(b"local configuration")
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    self.build()
                self.assertFalse(self.out.exists())
                path.unlink()

    def test_manifest_cannot_supply_unsafe_or_duplicate_windows_paths(self):
        path = self.inputs.host / "SHA256SUMS"
        original = path.read_bytes()
        for name in (
            "../outside.py",
            "lib/CON.py",
            "C:/private.py",
            "lib/x.py:stream",
            "lib\\file.py",
            "/root.py",
            "lib//x.py",
            "lib/_SSL.pyd",
        ):
            with self.subTest(name=name):
                data = original + inventory({name: b"unsafe"})
                path.write_bytes(data)
                with patch.object(launcher, "HOST_SUMS", sha(data)), self.assertRaises(ValueError):
                    self.build()
                self.assertFalse(self.out.exists())

    def test_reparse_point_is_rejected_before_use(self):
        original = Path.lstat
        linked = self.inputs.core / "dcc_mcp_core"

        def stat_with_junction(path):
            if path == linked:
                return SimpleNamespace(st_mode=original(path).st_mode, st_file_attributes=0x400)
            return original(path)

        with (
            patch.object(Path, "lstat", stat_with_junction),
            self.assertRaisesRegex(ValueError, "reparse"),
        ):
            self.build()
        self.assertFalse(self.out.exists())

    def test_existing_output_git_and_input_trees_are_protected(self):
        write(self.out, {"keep": b"unchanged"})
        write(self.root / "checkout", {".git": b"worktree"})
        for root in (self.out, self.root / "checkout/Native", self.inputs.host / "Native"):
            with self.subTest(root=root), self.assertRaises(ValueError):
                launcher.build_local(self.inputs, root)
        self.assertEqual(read(self.out), {"keep": b"unchanged"})
        self.assertFalse((self.inputs.host / "Native").exists())
        self.assertFalse((self.root / "checkout/Native").exists())

    def test_copy_failure_or_changed_bytes_never_publish_partial_output(self):
        original = shutil.copyfile
        before = set(self.root.iterdir())

        def corrupt(source, target):
            original(source, target)
            if target.name == launcher.GATEWAY:
                target.write_bytes(b"changed during copy")

        with patch.object(shutil, "copyfile", side_effect=corrupt), self.assertRaises(ValueError):
            self.build()
        self.assertEqual(before, set(self.root.iterdir()))
        with patch.object(shutil, "copyfile", side_effect=OSError), self.assertRaises(OSError):
            self.build()
        self.assertEqual(before, set(self.root.iterdir()))

    def test_rewritten_output_checksums_cannot_authorize_content(self):
        self.build()
        files = read(self.out)
        files.pop("SHA256SUMS")
        for name in (
            "dcc-mcp-server.exe",
            "BUILD-INFO.json",
            "licenses/dcc-mcp-unreal/NOTICE",
            "lib/sitecustomize.py",
        ):
            with self.subTest(name=name):
                write(
                    self.out,
                    {name: b"modified", "SHA256SUMS": inventory({**files, name: b"modified"})},
                )
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    launcher.verify(self.out)
                if name in files:
                    write(self.out, {name: files[name]})
                else:
                    (self.out / name).unlink()

    def test_smoke_is_limited_to_verified_disposable_version_commands(self):
        self.build()
        before = read(self.out)
        calls = []
        windows = SimpleNamespace(name="nt", environ={"SystemRoot": "Windows", "WINDIR": "Windows"})

        def run(command, **options):
            exe = Path(command[0])
            self.assertEqual(command[1:], ["--version"])
            self.assertNotEqual(exe.parent, self.out)
            self.assertEqual(exe.read_bytes(), before[exe.name])
            self.assertNotIn("PYTHONPATH", options["env"])
            self.assertEqual(options["env"]["USERPROFILE"], str(options["cwd"]))
            (exe.parent / "cache.pyc").write_bytes(b"generated")
            calls.append(exe)
            value = b"0.3.20" if exe.name == launcher.LAUNCHER else b"dcc-mcp-server 0.22.5"
            return SimpleNamespace(returncode=0, stdout=value + b"\r\n", stderr=b"")

        with (
            patch.object(launcher, "os", windows),
            patch.object(launcher.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
            patch.object(launcher.subprocess, "run", side_effect=run),
        ):
            launcher.smoke_versions(self.out)
            self.assertEqual(read(self.out), before)
            (self.out / launcher.LAUNCHER).write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                launcher.smoke_versions(self.out)
        self.assertEqual([p.name for p in calls], [launcher.LAUNCHER, launcher.GATEWAY])
        self.assertTrue(all(not p.exists() for p in calls))

    def test_cli_does_not_expose_private_input_locations_on_error(self):
        errors = io.StringIO()
        with redirect_stderr(errors), self.assertRaises(SystemExit) as stopped:
            launcher.main(["verify", str(self.root / "private-location")])
        self.assertEqual(stopped.exception.code, 2)
        self.assertNotIn(str(self.root), errors.getvalue())
        self.assertNotIn("private-location", errors.getvalue())

    def test_missing_license_reports_which_input_needs_attention(self):
        (self.inputs.python_dist / "install/LICENSE.txt").unlink()
        errors = io.StringIO()
        args = ["build-local", "--output", str(self.out)]
        for name, value in vars(self.inputs).items():
            args.extend(["--" + name.replace("_", "-"), str(value)])
        with redirect_stderr(errors), self.assertRaises(SystemExit) as stopped:
            launcher.main(args)
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("--python-dist", errors.getvalue())
        self.assertNotIn(str(self.root), errors.getvalue())
        self.assertFalse(self.out.exists())

    def test_failed_version_probe_stops_without_a_second_launch(self):
        self.build()
        before = set(self.root.iterdir())
        windows = SimpleNamespace(name="nt", environ={"SystemRoot": "Windows", "WINDIR": "Windows"})
        failure = SimpleNamespace(returncode=0, stdout=b"0.2.10", stderr=b"")
        with (
            patch.object(launcher, "os", windows),
            patch.object(launcher.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
            patch.object(launcher.subprocess, "run", return_value=failure) as run,
            self.assertRaisesRegex(ValueError, "Unexpected"),
        ):
            launcher.smoke_versions(self.out)
        run.assert_called_once()
        self.assertEqual(before, set(self.root.iterdir()))

    def test_windows_sharing_violation_retries_cleanup_without_replaying_the_probe(self):
        self.build()
        before = set(self.root.iterdir())
        windows = SimpleNamespace(name="nt", environ={"SystemRoot": "Windows", "WINDIR": "Windows"})
        cleanup = tempfile.TemporaryDirectory.cleanup
        attempts = []

        def locked_once(directory):
            attempts.append(directory.name)
            if len(attempts) == 1:
                locked = PermissionError("Windows sharing violation")
                locked.winerror = 32
                raise locked
            cleanup(directory)

        replies = [
            SimpleNamespace(returncode=0, stdout=version, stderr=b"")
            for version in (b"0.3.20", b"dcc-mcp-server 0.22.5")
        ]
        with (
            patch.object(launcher, "os", windows),
            patch.object(launcher.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
            patch.object(launcher.subprocess, "run", side_effect=replies) as run,
            patch.object(tempfile.TemporaryDirectory, "cleanup", locked_once),
            patch.object(launcher.time, "sleep") as wait,
        ):
            launcher.smoke_versions(self.out)
        self.assertEqual(run.call_count, 2)
        wait.assert_called_once()
        self.assertEqual(attempts, [attempts[0], attempts[0]])
        self.assertEqual(before, set(self.root.iterdir()))


if __name__ == "__main__":
    unittest.main()
