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
        self.assertEqual(WEB_RELEASE.filename, "dcc-assistant-web-0.1.11.zip")
        self.assertEqual(_web.RELEASE_VERSIONS[-4:], ("0.1.8", "0.1.9", "0.1.10", "0.1.11"))
        for version, expected in (
            ("0.1.0", "11b3018e1251218a355ab3ef6ded7e3ac9701762fc336c629fa2af58ee6892f2"),
            ("0.1.1", "1bf9693a9fd971499b52313561ef4fd1358c7122b7d63d7e6197fe7e024b7a2f"),
            ("0.1.3", "0be873bd9c1d5becd4339439bac81d52848948811716697ebc82cb3dd665c58f"),
            ("0.1.6", "a2ac5e8b8977a4d7b725f7b0d23a842dea64330e5878e9e6d2276ee7c07ee3b1"),
            ("0.1.7", "e0e6b2c33a9afd1be4de3e3f3cd2180939fb0ac97b01d63f7a593f7025c50d2c"),
            ("0.1.8", "976abd481dcc66cc652efa49401c74e8172f28f460f4f34f392b7a000e924e30"),
            ("0.1.9", "9c428e08c660a0ed0952e525ff530ca19ea87f9d583ca8ff61232651e645c6fe"),
            ("0.1.10", "c417708a7f2c1d30cb59cce274f2eb8d07c454e9d4ba8a3eb2eec379868fa241"),
            ("0.1.11", "4ba4a5cc1c541926db4e7aa1d2cbd92a4133796758f3921d9fc2af4d03cb88e0"),
            ("0.1.5", "359c3cb7a74d47ee159374e0f22d1c0b0f08036abfe11e4f459546f80b050c6b"),
            ("0.1.4", "8c592159d74a75b031f5ae426ba5d88dbab0b13b3945d411d580aaa486d3a937"),
        ):
            name = f"dcc-assistant-web-{version}.zip"
            release = web_release(Path("installed/unreal") / name)
            self.assertEqual((release.version, release.sha256), (version, expected))
            self.assertEqual(web_release(name, release), release)

    def test_same_version_builds_require_exact_identity(self):
        previous = _web.WebRelease(
            "0.1.6", "95dbde75099682510d2cd11c6620d0e7527b91401cb42843efcd708fbd710f6a"
        )
        self.assertIs(web_release(previous.filename), _web.LINKED)
        self.assertEqual(web_release(previous.filename, previous), previous)
        self.assertEqual(_web._LARGE[previous], (19_658_046, 110, 20_731_011))
        self.assertEqual(_web._LARGE[_web.LINKED], (19_887_579, 112, 21_773_274))
        self.assertEqual(_web._LARGE[_web.FOCUS], (19_899_875, 112, 21_816_988))
        self.assertEqual(_web._LARGE[_web.WORKBENCH], (19_907_723, 112, 21_843_167))
        self.assertEqual(_web._LARGE[_web.RECONNECT], (19_908_080, 112, 21_844_254))
        self.assertEqual(_web._LARGE[_web.LINKS], (19_909_098, 112, 21_847_436))
        self.assertEqual(_web._LARGE[_web.CURRENT], (19_909_893, 112, 21_849_197))
        self.assertIs(WEB_RELEASE, _web.CURRENT)
        self.assertIn(_web.CURRENT, _web.DEFERRED_RELEASES)
        self.assertIn(_web.LINKS, _web.DEFERRED_RELEASES)
        self.assertIn(_web.RECONNECT, _web.DEFERRED_RELEASES)
        self.assertIn(_web.WORKBENCH, _web.DEFERRED_RELEASES)
        # The local same-version build cannot substitute for the CI artifact.
        for release, digest in (
            (_web.RECONNECT, "f5452708da5ac0e14c14580825e73e1cec76cc2a204ac9821575aaaa269a2c8f"),
            (_web.LINKS, "7b312be8b5e04edbb077f9b17563ad21e085fe0a0bd82f24beb3aadf6e6365f6"),
            (_web.CURRENT, "ff1674185db0e354cb1505e0c8f8b9eb658e790596f39df8f57918f88bf67bbd"),
        ):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                web_release(release.filename, release._replace(sha256=digest))
        with self.assertRaisesRegex(ValueError, "filename"):
            web_release(WEB_RELEASE.filename, _web.WORKBENCH)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            web_release(WEB_RELEASE.filename, WEB_RELEASE._replace(sha256="0" * 64))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            web_release(previous.filename, previous._replace(sha256="a" * 64))
        with self.assertRaisesRegex(ValueError, "filename"):
            web_release(_web.UNIFIED.filename, previous)

    def test_wrong_filename_version_and_supplied_digest_are_rejected(self):
        for name in ("dcc-assistant-web-0.1.2.zip", "dcc-assistant-web-0.1.99.zip",
                     "dcc-assistant-web-0.1.1.ZIP", "host.js"):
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

    def test_large_archives_require_the_installed_sdk_pin(self):
        import types
        from unittest.mock import Mock

        for release in _web._LARGE:
            with self.subTest(version=release.version):
                pin = release._replace()
                sdk = types.ModuleType("dcc_assistant_host")
                bundle = types.ModuleType("dcc_assistant_host.bundle")
                motion = types.ModuleType("dcc_assistant_host.motion_archive")
                bundle.Release = _web.WebRelease
                bundle.PIN = _web.HANDOFF
                motion.MOTION = _web._LEGACY
                motion.STREAM, motion.WORKSPACE = _web.STREAM, _web.WORKSPACE
                sdk.bundle, sdk.motion_archive = bundle, motion
                files = {name: b"content" for name in _web._REQUIRED}
                files["index.html"] = (
                    b'<script type="module" src="./assets/a.js"></script>'
                    b'<link rel="stylesheet" href="./assets/a.css">'
                )
                files.update({"assets/a.js": b"module", "assets/a.css": b"style"})
                motion.read_pinned = Mock(return_value=files)
                size = _web._LARGE[release][0]
                path = Path(release.filename)
                modules = {m.__name__: m for m in (sdk, bundle, motion)}
                with patch.dict(sys.modules, modules), patch.object(
                    Path, "stat", return_value=types.SimpleNamespace(st_size=size)
                ):
                    with self.assertRaises(ValueError):
                        _web.dock_release(path)
                    bundle.PIN = pin
                    self.assertIs(_web.dock_release(path), pin)
                    if release in _web.DEFERRED_RELEASES:
                        with patch.object(Path, "stat", side_effect=AssertionError("Slate file I/O")):
                            self.assertIs(_web.resolve_dock_request(path), pin)
                            with self.assertRaises(ValueError):
                                _web.resolve_dock_request(path, pin._replace())
                        with (
                            patch.object(Path, "stat", return_value=types.SimpleNamespace(st_size=123)),
                            self.assertRaisesRegex(ValueError, "size"),
                        ):
                            _web.read_archive(path, pin)
                    for untrusted in (release, pin._replace(), None):
                        with self.assertRaises(ValueError):
                            _web.read_archive(path, untrusted)
                    self.assertEqual(_web.read_archive(path, pin)[0], pin.sha256)
                    motion.read_pinned.assert_called_once_with(path, pin)
                    with patch.object(_web, "verify_release") as builder:
                        _web.read_build_inputs(path, release)
                        builder.assert_called_once_with(path, release)
                        _web.read_build_inputs(path, pin)
                        self.assertEqual(motion.read_pinned.call_count, 2)
                        with self.assertRaises(ValueError):
                            _web.read_build_inputs(path, pin._replace())
                    with self.assertRaises(ValueError):
                        _web.dock_release(path, _web.WEB_RELEASE)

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
