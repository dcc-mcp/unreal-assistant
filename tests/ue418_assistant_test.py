"""Offline contracts only. No editor, browser, or production runtime is started."""

import hashlib
import json
import os
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import stage_ue418_assistant as installer
from native_inputs import BuildError

from unreal_assistant import _web

sys.path.pop(0)


def fixture():
    return {
        "index.html": b'<script type="module" src="./assets/index.js"></script>'
                      b'<link rel="stylesheet" href="./assets/index.css">',
        "assets/index.js": b'import("../host.js")',
        "assets/index.css": b"body{}",
        "host.js": b"export function mountAssistant(){}",
        "LICENSE": b"license",
        "NOTICE": b"notice",
        "legal/THIRD-PARTY-NOTICES.txt": b"third parties",
    }


def fixture_release(archive):
    """A hashable pin with the same filename/sha256 contract as a WebRelease.

    Callers that exercise the verifier's large-archive lookup need a hashable
    pin; make_package stays mutable for tests that deliberately change a field.
    """
    return _web.WebRelease("0.1.0", installer.sha256(archive))


def make_package(directory, files):
    archive = directory / "dcc-assistant-web-0.1.0.zip"
    with zipfile.ZipFile(archive, "w") as package:
        for name, data in files.items():
            package.writestr(name, data)
    return archive, SimpleNamespace(filename=archive.name, sha256=installer.sha256(archive))


class LegacyAssistantTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.dict(_web._RELEASES))
        self.output = self.root / installer.PLUGIN
        self.runtime = self.root / installer.DLL.name
        # Non-executable structural fixture, never loaded.
        pe = bytearray(512)
        pe[:2] = b"MZ"
        struct.pack_into("<I", pe, 60, 128)
        struct.pack_into("<4sHH12xHHH", pe, 128, b"PE\0\0", 0x8664, 1, 240, 0x2022, 0x20B)
        self.runtime.write_bytes(pe)
        header = self.root / "bindings/c/include/auroraview.h"
        header.parent.mkdir(parents=True)
        header.write_text("// fixture")
        (self.root / "LICENSE").write_text("fixture")
        self.archive, self.release = make_package(self.root, fixture())
        _web._RELEASES[self.archive.name] = self.release

    def stage(self, release):
        _web._RELEASES[self.archive.name] = release
        installer.stage(self.archive, release, self.root, self.runtime, self.output)

    def test_verifier_accepts_a_hashable_fixture_pin(self):
        # verify_release looks its pin up in _LARGE, which requires a hashable
        # release. The CLI's default unsigned path uses this exact contract.
        release = fixture_release(self.archive)
        self.assertEqual(release.filename, self.archive.name)
        self.assertEqual(release.sha256, self.release.sha256)
        with patch.dict(_web._RELEASES, {self.archive.name: release}):
            digest, files, styles = _web.verify_release(self.archive, release)
        self.assertEqual(digest, release.sha256)
        self.assertEqual(len(files), len(fixture()))
        self.assertEqual(styles, ["assets/index.css"])

    def test_structure_inspection_rejects_a_release_argument(self):
        # A read-only structure report must never claim to check a release; a
        # --release on this path used to be silently ignored.
        script = ROOT / "scripts" / "stage_ue418_assistant.py"
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1")
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(script), str(self.archive), "--release", "0.1.5"],
            capture_output=True, text=True, encoding="utf-8", env=env, check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--release cannot be combined", result.stderr)
        self.assertNotIn("structure_only", result.stdout)
        self.assertFalse(self.output.exists())

    def test_inspection_is_read_only_and_never_grants_trust(self):
        report = installer.inspect_archive(self.archive)
        self.assertEqual(report["sha256"], self.release.sha256)
        self.assertFalse(report["release_authorized"])
        self.assertFalse(self.output.exists())
        with self.assertRaisesRegex(ValueError, "pin"):
            self.stage(None)
        self.release.sha256 = "0" * 64
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.stage(self.release)
        self.release.filename = "other.zip"
        with self.assertRaisesRegex(ValueError, "filename"):
            self.stage(self.release)
        self.assertFalse(self.output.exists())

    def test_original_archive_members_and_dll_pinned_in_build(self):
        self.stage(self.release)
        descriptor = json.loads((self.output / (installer.PLUGIN + ".uplugin")).read_text())
        self.assertFalse(descriptor["EnabledByDefault"])
        self.assertEqual(descriptor["Modules"][0]["Type"], "EditorNoCommandlet")
        self.assertEqual(descriptor["Modules"][0]["WhitelistPlatforms"], ["Win64"])
        private = self.output / installer.MODULE / "Private"
        manifest = (private / "AssistantFiles.inl").read_text().splitlines()
        self.assertIn(installer.DLL.as_posix(), manifest[0])
        self.assertIn(installer.sha256(self.runtime), manifest[0])
        rules = (self.output / "Config/FilterPlugin.ini").read_text()
        self.assertIn("/ThirdParty/AuroraView/...", rules)
        self.assertIn("/AssistantRelease.sha256", rules)
        self.assertEqual(len(manifest), len(fixture()) + 1)
        for name, data in fixture().items():
            path = installer.WEB / name
            self.assertEqual((self.output / path).read_bytes(), data)
            self.assertIn(f'{{L"{path.as_posix()}", "{hashlib.sha256(data).hexdigest()}"}},', manifest)
        self.assertEqual(installer.sha256(self.archive), self.release.sha256)
        with self.assertRaisesRegex(ValueError, "new plugin"):
            self.stage(self.release)

    def test_incompatible_runtime_does_not_publish_partial_plugin(self):
        self.runtime.write_bytes(b"not a DLL")
        with self.assertRaises(BuildError):
            self.stage(self.release)
        self.assertFalse(self.output.exists())

    def test_native_owner_uses_the_installed_adapter_contract_outside_web_root(self):
        header = "IDccMcpUnrealIdentity418.h"
        adapter = self.root / "adapter"
        public = adapter / "unreal/plugin/Source/DccMcpUnreal/Public"
        public.mkdir(parents=True)
        with self.assertRaises(FileNotFoundError):
            installer.stage(self.archive, self.release, self.root, self.runtime, self.output, adapter)
        self.assertFalse(self.output.exists())
        (public / header).write_text("// exact owner interface")
        for notice in ("LICENSE", "NOTICE"):
            (adapter / notice).write_text(notice)
        with (
            patch.object(installer, "_verify_fixed_runtime", side_effect=ValueError("wrong runtime")),
            self.assertRaisesRegex(ValueError, "wrong runtime"),
        ):
            installer.stage(self.archive, self.release, self.root, self.runtime, self.output, adapter)
        self.assertFalse(self.output.exists())
        with patch.object(installer, "_verify_fixed_runtime") as verify:
            installer.stage(self.archive, self.release, self.root, self.runtime, self.output, adapter)
        verify.assert_called_once()
        private = self.output / installer.MODULE / "Private"
        self.assertEqual((private / header).read_bytes(), (public / header).read_bytes())
        self.assertIn("AV418_DCC_MCP_OWNER 1", (private / "AssistantOwner.inl").read_text())
        self.assertTrue((private / "AssistantLaunch.h").is_file())
        self.assertFalse((self.output / installer.WEB / header).exists())
        web = self.output / installer.WEB
        self.assertIn(installer.BRIDGE, (web / installer.PANEL).read_text(encoding="utf-8"))
        self.assertEqual((web / "index.html").read_bytes(), fixture()["index.html"])
        self.assertEqual((web / installer.BRIDGE).read_bytes(), (installer.TEMPLATE / installer.BRIDGE).read_bytes())
        manifest = (private / "AssistantFiles.inl").read_text()
        config = (private / "Assistant418.h").read_text()
        assert '"title":"DCC Buddy for Unreal"' in config
        assert '"assistant.progress"' in config
        self.assertIn(installer.sha256(web / installer.BRIDGE), manifest)
        self.assertIn(installer.sha256(web / installer.PANEL), manifest)

    def test_reserved_host_files_cannot_shadow_signed_frontend_members(self):
        for name in (installer.BRIDGE.upper(), installer.PANEL):
            with self.assertRaisesRegex(ValueError, "Reserved"):
                installer._panel_files({**fixture(), name: b"additional"})

    def test_native_document_preserves_local_policy_without_workbench_frames(self):
        page = installer._panel_files(fixture())[installer.PANEL].decode()
        for directive in ("default-src 'none'", "script-src 'self'", "connect-src 'none'",
                          "frame-src 'none'", "base-uri 'none'", "form-action 'none'",
                          "object-src 'none'", "img-src 'self' data: blob:"):
            self.assertIn(directive, page)
        self.assertLess(page.index("Content-Security-Policy"), page.index("<script"))
        self.assertNotIn("http://", page)
        self.assertNotIn("unsafe-eval", page)

    def test_same_version_rebuild_cannot_replace_the_ci_archive(self):
        for release in (_web.WORKBENCH, _web.RECONNECT, _web.LINKS, _web.CURRENT):
            with self.subTest(version=release.version):
                path = self.root / release.filename
                with path.open("xb") as stream:
                    stream.truncate(_web._LARGE[release][0])
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    installer.stage(path, release, self.root, self.runtime, self.output)
                self.assertFalse(self.output.exists())

    def test_service_is_pinned_outside_the_web_root_and_checked_before_compiling(self):
        public = self.root / "unreal/plugin/Source/DccMcpUnreal/Public"
        public.mkdir(parents=True)
        (public / "IDccMcpUnrealIdentity418.h").write_text("// owner")
        (self.root / "NOTICE").write_text("notice")
        service = self.root / "dcc-buddy-service.exe"
        service.write_bytes(b"non-executable packaging fixture")
        receipt = self.root / "build-receipt.json"
        pair = {"web_sha256": self.release.sha256, "service_sha256": installer.sha256(service)}
        args = (self.archive, self.release, self.root, self.runtime, self.output, self.root, service)
        with patch.object(installer, "_verify_fixed_runtime"), patch.object(installer, "build_module") as build:
            with self.assertRaisesRegex(ValueError, "service SHA-256"):
                installer.stage(*args, "0" * 64, ubt_plugin_root=self.root, engine_root=self.root)
            build.assert_not_called()
            self.assertFalse(self.output.exists())
            receipt.write_text(json.dumps({**pair, "web_sha256": "1" * 64}))
            with self.assertRaisesRegex(ValueError, "build receipt"):
                installer.stage(*args, service_receipt=receipt)
            receipt.write_text(json.dumps(pair))
            with self.assertRaisesRegex(ValueError, "build receipt"):
                installer.stage(*args, "0" * 64, service_receipt=receipt)
            installer.stage(*args, service_receipt=receipt)
        self.assertFalse((self.output / installer.WEB / service.name).exists())
        copy = self.output / installer.DLL.parent / service.name
        self.assertEqual(copy.read_bytes(), service.read_bytes())
        private = self.output / installer.MODULE / "Private"
        self.assertIn(installer.sha256(service), (private / "AssistantFiles.inl").read_text())
        self.assertIn("AV418_PACKAGED_SERVICE 1", (private / "AssistantOwner.inl").read_text())
        self.assertFalse((private / "AssistantLaunch.h").exists())

    def test_rejects_bad_windows_members_even_with_matching_digest(self):
        link = zipfile.ZipInfo("assets/link.js")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        # ZipInfo normally rewrites backslashes to slashes on Windows.
        backslash = zipfile.ZipInfo()
        backslash.filename = "assets\\x"
        for name in ("../escape", "/root", "assets/CON.txt", "host.JS", "assets/doc.",
                     "assets/x:stream", "assets//x", backslash, 'assets/x".js', link):
            with self.subTest(name=name):
                files = fixture()
                files[name] = b"unsafe"
                self.archive, pin = make_package(self.root, files)
                with self.assertRaisesRegex(ValueError, "Windows"):
                    self.stage(pin)
                self.assertFalse(self.output.exists())

    def test_missing_resources_or_external_module_fail_before_staging(self):
        for key in ("host.js", "index.html", "assets/index.css", "assets/index.js", "LICENSE"):
            files = fixture()
            del files[key]
            self.archive, pin = make_package(self.root, files)
            with self.assertRaises(ValueError):
                self.stage(pin)
        files = fixture()
        files["index.html"] = files["index.html"].replace(b"./assets/", b"https://example.invalid/")
        self.archive, pin = make_package(self.root, files)
        with self.assertRaisesRegex(ValueError, "nonlocal"):
            self.stage(pin)
        self.assertFalse(self.output.exists())

    def test_resource_limits(self):
        files = fixture()
        files.update({f"assets/{i}": b"x" for i in range(512)})
        self.archive, pin = make_package(self.root, files)
        with self.assertRaisesRegex(ValueError, "resource limits"):
            self.stage(pin)
        with self.archive.open("wb") as archive:
            archive.truncate(_web.MAX_ARCHIVE + 1)
        with self.assertRaisesRegex(ValueError, "too large"):
            self.stage(pin)
        with self.assertRaisesRegex(ValueError, "too large"):
            installer.inspect_archive(self.archive)
        pin.sha256 = installer.sha256(self.archive)
        with self.assertRaisesRegex(ValueError, "too large"):
            self.stage(pin)
        self.assertFalse(self.output.exists())

    def test_entry_cannot_redirect_local_modules_or_include_remote_scripts(self):
        for addition in (b'<base href="https://example.invalid/">',
                         b'<script src="https://example.invalid/code.js"></script>'):
            files = fixture()
            files["index.html"] = addition + files["index.html"]
            self.archive, pin = make_package(self.root, files)
            with self.assertRaises(ValueError):
                self.stage(pin)
            self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
