"""The Unreal caller selects a reviewed archive independently of the SDK's default."""

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(ROOT / "src"), *sys.path]):
    from unreal_assistant import WEB_RELEASE, _assets, _web, web_release


class WebReleaseTests(unittest.TestCase):
    def test_exact_release_and_legacy_pair(self):
        self.assertEqual(WEB_RELEASE.filename, "dcc-assistant-web-0.1.1.zip")
        for version, expected in (
            ("0.1.0", "11b3018e1251218a355ab3ef6ded7e3ac9701762fc336c629fa2af58ee6892f2"),
            ("0.1.1", "1bf9693a9fd971499b52313561ef4fd1358c7122b7d63d7e6197fe7e024b7a2f"),
        ):
            name = f"dcc-assistant-web-{version}.zip"
            release = web_release(Path("installed/unreal") / name)
            self.assertEqual((release.version, release.sha256), (version, expected))
            self.assertEqual(web_release(name, release), release)

    def test_wrong_filename_version_and_supplied_digest_are_rejected(self):
        for name in ("dcc-assistant-web-0.1.2.zip", "dcc-assistant-web-0.1.1.ZIP", "host.js"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                web_release(name)
        with self.assertRaises(ValueError):
            web_release("dcc-assistant-web-0.1.0.zip", WEB_RELEASE)
        with tempfile.TemporaryDirectory() as temp:
            for version in ("0.1.0", "0.1.1"):
                path = Path(temp) / f"dcc-assistant-web-{version}.zip"
                path.write_bytes(b"not approved")
                forged = _web.WebRelease(version, hashlib.sha256(path.read_bytes()).hexdigest())
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    _assets.verified_assets(path, forged)
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    _assets.verified_assets(path, web_release(path))

    def test_styles_follow_the_local_entry_in_order(self):
        files = {
            "index.html": b'<script type="module" src="./assets/main.js"></script>'
            b'<link rel="stylesheet" href="./assets/z.css">'
            b'<link rel="stylesheet" href="./assets/a.css">',
            "assets/main.js": b"js",
            "assets/a.css": b"a",
            "assets/z.css": b"z",
            "assets/unused.css": b"other",
        }
        self.assertEqual(_web.entry_styles(files), ["assets/z.css", "assets/a.css"])
        for url in (b"//elsewhere/x.css", b"/assets/x.css", b"data:text/css,body{}", b"../x.css"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                _web.entry_styles(
                    {**files, "index.html": files["index.html"].replace(b"./assets/z.css", url)}
                )
