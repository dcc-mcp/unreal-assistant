"""Exercise freshly built kit bytes only, in a private build directory without an editor."""

import argparse
import hashlib
import json
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def verify(directory, plugin=None, service_sha256=None):
    # The build tool authenticated the kit and checked the install inventory first.
    sys.path[:0] = [str(directory / "python"), str(ROOT / "tests")]
    from dcc_assistant_host import bundle

    from unreal_assistant import _assets, _web

    if not Path(_web.__file__).resolve().is_relative_to((directory / "python").resolve()):
        raise ValueError("Expected the packaged Unreal validator")

    # Import only after loading the deployed package. Staging prepends its own src/.
    from ue418_assistant_test import LegacyAssistantTests, installer

    entry = bundle.packaged_entry()
    archive = directory / "unreal" / bundle.PIN.filename
    # The original 0.1.0 motion candidate has its own SDK-only release pin.
    # Two 0.1.6 builds share a filename, so the installed digest must select one.
    if bundle.PIN.filename == _web._LEGACY.filename:
        published = _web._LEGACY
        members = 110
    else:
        published = _web.web_release(archive, bundle.PIN)
        members = _web._LARGE[published][1]
    if _web.dock_release(archive) is not bundle.PIN:
        raise ValueError("The default dock did not resolve the candidate SDK pin")
    digest, files, css = installer.read_archive(archive, bundle.PIN)
    if digest != bundle.PIN.sha256 or len(files) != members:
        raise ValueError("Unexpected UE 4.18 release")
    selected, styles = _assets.verified_assets(archive, bundle.PIN)
    if "host.js" not in selected or styles != css or len(styles) != 1:
        raise ValueError("Incomplete UE5 dock payload")
    if sum(name.endswith(".webp") for name in selected) != 57:
        raise ValueError("UE5 lost portrait or motion sheets")
    for name, data in files.items():
        if (entry.parent / name).read_bytes() != data:
            raise ValueError("SDK/Unreal content differs: " + name)
        if name.endswith((".webp", ".png", ".js", ".css", ".svg")) and selected.get(name) != data:
            raise ValueError("UE5 dock lost an asset: " + name)

    class OfflineStaging(LegacyAssistantTests):
        def runTest(self):
            # This existing test fixture supplies an inert PE header and a stub C header.
            # No DLL is loaded, no native binaries or fixtures enter the candidate.
            self.archive = archive
            # The legacy test fixture installs a synthetic ordinary release. Restore
            # the real table so the candidate cannot pass by replacing that release.
            with patch.dict(_web._RELEASES, {archive.name: published}):
                installer.stage(archive, bundle.PIN, self.root, self.runtime, self.output)
            table = (self.output / installer.MODULE / "Private/AssistantFiles.inl").read_text()
            for name, data in files.items():
                relative = installer.WEB / name
                self.assertEqual((self.output / relative).read_bytes(), data)
                self.assertIn(hashlib.sha256(data).hexdigest(), table)
            self.assertIn(installer.BRIDGE, installer._panel_files(files))
            with self.assertRaises(ValueError):
                installer.inspect_archive(archive)
            copy = bundle.PIN._replace()
            for reader in (_assets.verified_assets, installer.read_archive, _web.dock_release):
                with self.assertRaises(ValueError):
                    reader(archive, copy)
            changed = self.root / archive.name
            shutil.copyfile(archive, changed)
            with changed.open("r+b") as stream:
                stream.write(b"BAD!")
            for reader in (_assets.verified_assets, installer.read_archive):
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    reader(changed, bundle.PIN)
            with changed.open("ab") as stream:
                stream.write(b"extra")
            for reader in (_assets.verified_assets, installer.read_archive, _web.dock_release):
                with self.assertRaisesRegex(ValueError, "size"):
                    reader(changed, bundle.PIN)
            with patch.object(bundle, "_ASSETS", {}):
                for reader in (_assets.verified_assets, installer.read_archive):
                    with self.assertRaisesRegex(ValueError, "per-file"):
                        reader(archive, bundle.PIN)
            web = self.root / "_web"
            shutil.copytree(entry.parent, web)
            altered = web / next(n for n in selected if n.endswith(".webp"))
            altered.write_bytes(b"changed")
            with (
                patch.object(bundle, "__file__", str(self.root / "bundle.py")),
                self.assertRaises(bundle.NotReady),
            ):
                bundle.packaged_entry()

    result = unittest.TextTestRunner().run(OfflineStaging())
    if not result.wasSuccessful():
        raise ValueError("Offline UE staging failed")
    if published in _web.DEFERRED_RELEASES or plugin is not None:
        from verify_web_release import check_dock, check_graph, check_plugin

        checked, assets = check_graph(archive)
        if plugin is not None:
            check_plugin(plugin, archive, checked, service_sha256, bundle.PIN)
        if published in _web.DEFERRED_RELEASES:
            check_dock(archive, assets, handoffs=True)
    print(
        json.dumps(
            {
                "web_members": len(files),
                "ue5_assets": len(selected),
                "ue418_staging": "compiled manifest verified" if plugin else "inert fixture",
                "native_runtime": "not tested",
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--plugin", type=Path, help="Staged native plugin with its compiled module")
    parser.add_argument("--service-sha256", help="Only for the standalone native build")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O to enable test assertions")
    if args.service_sha256 and not args.plugin:
        parser.error("--service-sha256 requires --plugin")
    verify(args.directory, args.plugin, args.service_sha256)
