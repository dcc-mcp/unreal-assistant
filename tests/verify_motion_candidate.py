"""Exercise freshly built kit bytes only, in a private build directory without an editor."""

import hashlib
import json
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def verify(directory):
    # The build tool authenticated the kit and checked the install inventory first.
    sys.path[:0] = [str(directory / "python"), str(ROOT / "tests")]
    from dcc_assistant_host import bundle
    from ue418_assistant_test import LegacyAssistantTests, installer
    from unreal_assistant import _assets

    entry = bundle.packaged_entry()
    archive = directory / "unreal" / bundle.PIN.filename
    digest, files = installer._read_archive(archive, bundle.PIN)
    if digest != bundle.PIN.sha256 or len(files) != 110:
        raise ValueError("Unexpected UE 4.18 release")
    selected, styles = _assets.verified_assets(archive, bundle.PIN)
    if "host.js" not in selected or len(styles) != 1:
        raise ValueError("Incomplete UE5 dock payload")
    if sum(name.endswith(".webp") for name in selected) != 57:
        raise ValueError("UE5 lost portrait or motion sheets")
    for name, data in files.items():
        if (entry.parent / name).read_bytes() != data:
            raise ValueError("SDK/Unreal content differs: " + name)
        if (
            name.endswith((".webp", ".png", ".js", ".css", ".svg"))
            and selected.get(name) != data
        ):
            raise ValueError("UE5 dock lost an asset: " + name)

    class OfflineStaging(LegacyAssistantTests):
        def runTest(self):
            # This existing test fixture supplies an inert PE header and a stub C header.
            # No DLL is loaded, no native binaries or fixtures enter the candidate.
            self.archive = archive
            self.stage(bundle.PIN)
            table = (
                self.output / installer.MODULE / "Private/AssistantFiles.inl"
            ).read_text()
            for name, data in files.items():
                relative = installer.WEB / name
                self.assertEqual((self.output / relative).read_bytes(), data)
                self.assertIn(hashlib.sha256(data).hexdigest(), table)
            self.assertIn(installer.BRIDGE, installer._panel_files(files))
            with self.assertRaises(ValueError):
                installer.inspect_archive(archive)
            copy = bundle.PIN._replace()
            for reader in (_assets.verified_assets, installer._read_archive):
                with self.assertRaises(ValueError):
                    reader(archive, copy)
            changed = self.root / archive.name
            shutil.copyfile(archive, changed)
            with changed.open("r+b") as stream:
                stream.write(b"BAD!")
            for reader in (_assets.verified_assets, installer._read_archive):
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    reader(changed, bundle.PIN)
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
    print(
        json.dumps(
            {
                "web_members": len(files),
                "ue5_assets": len(selected),
                "ue418_staging": "inert fixture",
                "native_runtime": "not tested",
            }
        )
    )


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
