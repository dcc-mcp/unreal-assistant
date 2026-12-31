"""Exercise native boundaries without Unreal, AuroraView, a service or an SDK."""

import hashlib
import json
import os
import runpy
import sys
import tempfile
import threading
import unittest
import warnings
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(ROOT / "src"), *sys.path]):
    import unreal_assistant as assistant
    from unreal_assistant import _dock, _editor, _web
    from unreal_assistant._editor import instance_id


class MenuEntry:
    def init_entry(self, owner, menu, section, name, title):
        self.owner = owner
        self.menu = menu
        self.title = title

    def register_menu_entry(self):
        return sys.modules["unreal"].ToolMenus.get().register(self)


class Asset:
    def set_editor_property(self, name, value):
        setattr(self, name, value)


class Session:
    def __init__(self, identity, host):
        self.identity = identity
        self.host = host
        self.close = Mock()
        self.limit = 1024 * 1024

    def call(self, intent):
        return self._post("getSnapshot", {})

    def _post(self, operation, payload, timeout=10):
        self.last_timeout = timeout
        return {"composer": {"imageBytes": self.limit}}


class Bridge:
    def __init__(self, view, url, identity, transport, *, read_context, host_surface):
        self.transport = transport.call.__self__
        self.interface = transport
        self.identity = identity
        self.read_context = read_context
        self.host_surface = host_surface
        self.ready = Mock(return_value=True)
        self.submit = Mock(return_value="ticket")
        self.collect = Mock(return_value={"status": "pending"})
        self.close = Mock(side_effect=transport.close)
        self.bootstrap_script = Mock(return_value="/* packaged bootstrap */")


def fake_unreal():
    library = Mock()
    library.get_packaged_dock_message_limit.return_value = 2 * 1024 * 1024
    library.is_packaged_dock_open.return_value = False

    def opened(*args):
        library.is_packaged_dock_open.return_value = True
        return ""  # UE's successful bool + OutError projection.

    def closed(view):
        library.is_packaged_dock_open.return_value = False

    library.open_packaged_dock.side_effect = opened
    library.close_packaged_dock.side_effect = closed
    return SimpleNamespace(
        uclass=lambda: lambda cls: cls,
        ufunction=lambda override: lambda fn: fn,
        AuroraViewDockCallHandler=object,
        AuroraViewDockLibrary=library,
        AuroraViewDockAsset=Asset,
        ToolMenuEntryScript=MenuEntry,
        ToolMenus=Mock(),
        log_error=Mock(),
        register_slate_post_tick_callback=Mock(return_value=0),
        unregister_slate_post_tick_callback=Mock(),
    )


class EditorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.archive = Path(directory.name) / "dcc-assistant-web-0.1.0.zip"
        self.enterContext(patch.dict(_web._RELEASES))
        self.release = self.pack(
            {
                "host.js": b"host",
                "assets/main.css": b"css",
                "assets/index.js": b"index",
                "index.html": b'<script type="module" src="./assets/index.js"></script>'
                b'<link rel="stylesheet" href="./assets/main.css">',
                "LICENSE": b"license",
                "NOTICE": b"notice",
                "legal/THIRD-PARTY-NOTICES.txt": b"third parties",
            }
        )
        self.server = SimpleNamespace(is_running=True, instance_id=str(uuid4()))
        self.ue = fake_unreal()
        self.library = self.ue.AuroraViewDockLibrary
        self.menus = self.ue.ToolMenus.get()
        self.bridges = []

        def make_bridge(*args, **kwargs):
            bridge = Bridge(*args, **kwargs)
            self.bridges.append(bridge)
            return bridge

        self.web_bridge = SimpleNamespace(WebBridge=make_bridge)
        self.enterContext(
            patch.dict(
                sys.modules,
                {
                    "unreal": self.ue,
                    "dcc_assistant_host": SimpleNamespace(),
                    "dcc_assistant_host.bundle": SimpleNamespace(PIN=self.release),
                    "dcc_assistant_host.context": SimpleNamespace(SourceContext=SimpleNamespace),
                    "dcc_assistant_host.desktop": SimpleNamespace(DesktopSession=Session),
                    "dcc_assistant_host.web_bridge": self.web_bridge,
                },
            )
        )
        self.addCleanup(assistant.unregister)

    def _write_registry(self, rows, *, root=None):
        if root is None:
            directory = tempfile.TemporaryDirectory()
            self.addCleanup(directory.cleanup)
            root = Path(directory.name)
        root.mkdir(parents=True, exist_ok=True)
        (root / "services.json").write_text(json.dumps(rows), encoding="utf-8")
        return root

    def test_native_registration_reads_the_bound_unreal_identity(self):
        self.addCleanup(_editor._native_proxies.clear)
        identity = str(uuid4())
        registry = self._write_registry(
            [{
                "dcc_type": "unreal",
                "instance_id": identity.upper(),
                "pid": os.getpid(),
                "status": "available",
            }]
        )
        with patch.dict(os.environ, {"DCC_MCP_REGISTRY_DIR": str(registry)}):
            proxy = assistant.native_registration()
            self.assertIsNotNone(proxy)
            self.assertTrue(proxy.is_running)
            self.assertEqual(instance_id(proxy, os.getpid()), identity)
            self.assertIs(assistant.native_registration(), proxy)

    def test_native_registration_defaults_to_registry_live_and_accepts_busy(self):
        self.addCleanup(_editor._native_proxies.clear)
        profile_dir = tempfile.TemporaryDirectory()
        self.addCleanup(profile_dir.cleanup)
        identity = str(uuid4())
        live_dir = Path(profile_dir.name) / ".dcc-mcp" / "registry-live"
        self._write_registry(
            {"instances": [{
                "dcc_type": "unreal",
                "instance_id": identity,
                "host_pid": os.getpid(),
                "status": "busy",
            }]},
            root=live_dir,
        )
        env = {"USERPROFILE": profile_dir.name, "HOME": profile_dir.name}
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("DCC_MCP_REGISTRY_DIR", None)
            proxy = assistant.native_registration()
        self.assertIsNotNone(proxy)
        self.assertEqual(instance_id(proxy, os.getpid()), identity)

    def test_native_registration_rejects_foreign_invalid_or_corrupt_rows(self):
        self.addCleanup(_editor._native_proxies.clear)
        bad_rows = [
            {"dcc_type": "maya", "instance_id": str(uuid4()), "pid": os.getpid()},
            {"dcc_type": "unreal", "instance_id": str(uuid4()), "pid": os.getpid() + 1},
            {"dcc_type": "unreal", "instance_id": str(uuid4()), "pid": True},
            {"dcc_type": "unreal", "instance_id": str(uuid4()), "pid": os.getpid(), "status": "offline"},
            {"dcc_type": "unreal", "instance_id": str(UUID(int=0)), "pid": os.getpid()},
            {"dcc_type": "unreal", "instance_id": uuid4().hex, "pid": os.getpid()},
            {"dcc_type": "unreal", "instance_id": "not-a-uuid", "pid": os.getpid()},
        ]
        for row in bad_rows:
            with self.subTest(row=row):
                registry = self._write_registry([row])
                with patch.dict(os.environ, {"DCC_MCP_REGISTRY_DIR": str(registry)}):
                    self.assertIsNone(assistant.native_registration())
        registry = self._write_registry([])
        (registry / "services.json").write_text("{corrupt", encoding="utf-8")
        with patch.dict(os.environ, {"DCC_MCP_REGISTRY_DIR": str(registry)}):
            self.assertIsNone(assistant.native_registration())

    def test_menu_falls_back_to_native_registration_and_reuses_dock(self):
        self.addCleanup(_editor._native_proxies.clear)
        identity = str(uuid4())
        registry = self._write_registry(
            [{"dcc_type": "unreal", "instance_id": identity, "pid": os.getpid()}]
        )
        with patch.dict(os.environ, {"DCC_MCP_REGISTRY_DIR": str(registry)}):
            assistant.register_menu(self.archive, lambda: None)
            entry = self.menus.register.call_args.args[0]
            self.assertTrue(entry.can_execute(None))
            entry.execute(None)
            self.library.open_packaged_dock.assert_called_once()
            self.assertEqual(self.bridges[0].identity, identity)
            # Re-clicking with the same live registration reuses the proxy and dock.
            entry.execute(None)
            self.library.open_packaged_dock.assert_called_once()
            self.bridges[0].close.assert_not_called()
            # Removing the row invalidates the dynamic proxy after the TTL window.
            self._write_registry([], root=registry)
            with patch.object(_editor.time, "monotonic", return_value=_editor.time.monotonic() + 1.0):
                self.assertFalse(entry.can_execute(None))
                self.assertIsNone(self.bridges[0].read_context().instance_id)
                self.ue.register_slate_post_tick_callback.call_args.args[0](0.1)
            self.bridges[0].close.assert_called_once()

    def test_native_registration_replaces_proxy_when_uuid_changes(self):
        self.addCleanup(_editor._native_proxies.clear)
        first_id = str(uuid4())
        second_id = str(uuid4())
        registry = self._write_registry(
            [{"dcc_type": "unreal", "instance_id": first_id, "pid": os.getpid()}]
        )
        with patch.dict(os.environ, {"DCC_MCP_REGISTRY_DIR": str(registry)}):
            first = assistant.native_registration()
            self._write_registry(
                [{"dcc_type": "unreal", "instance_id": second_id, "pid": os.getpid()}],
                root=registry,
            )
            second = assistant.native_registration()
            self.assertIsNot(first, second)
            self.assertEqual(second.instance_id, second_id)
            with patch.object(_editor.time, "monotonic", return_value=_editor.time.monotonic() + 1.0):
                self.assertFalse(first.is_running)
                self.assertTrue(second.is_running)

    def pack(self, files):
        with zipfile.ZipFile(self.archive, "w") as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        release = SimpleNamespace(
            filename=self.archive.name, sha256=hashlib.sha256(self.archive.read_bytes()).hexdigest()
        )
        _web._RELEASES[self.archive.name] = release
        return release

    def show(self):
        assistant.show(self.archive, self.server)
        return self.library.open_packaged_dock.call_args.args[-1]

    def test_open_reuses_one_dock_and_only_passes_verified_assets(self):
        self.server.instance_id = self.server.instance_id.upper()
        handler = self.show()
        self.assertIs(self.show(), handler)
        self.library.open_packaged_dock.assert_called_once()
        self.ue.register_slate_post_tick_callback.assert_called_once()
        view, fragment, title, assets, methods, _ = self.library.open_packaged_dock.call_args.args
        self.assertEqual(title, "DCC Buddy")
        self.assertIn("packaged bootstrap", fragment)
        self.assertIn("assets/main.css", fragment)
        self.assertEqual(
            {a.relative_path: bytes(a.bytes) for a in assets},
            {"host.js": b"host", "assets/main.css": b"css", "assets/index.js": b"index"},
        )
        self.assertEqual(methods, ["assistant.ready", "assistant.submit", "assistant.collect"])
        (bridge,) = self.bridges
        bridge.bootstrap_script.assert_called_once_with(packaged_document=True)
        self.assertEqual(bridge.host_surface, "unreal")
        self.assertEqual(bridge.transport.host, "unreal")
        self.assertEqual(bridge.transport.identity, self.server.instance_id.lower())
        self.assertEqual(bridge.identity, bridge.transport.identity)
        self.assertEqual(
            bridge.read_context(),
            SimpleNamespace(instance_id=bridge.identity, source="unreal-panel", dcc="unreal"),
        )
        assistant.close()
        assistant.close()
        self.library.close_packaged_dock.assert_called_once_with(view)
        self.ue.unregister_slate_post_tick_callback.assert_called_once_with(0)
        bridge.close.assert_called_once()

    def test_cef_document_flattening_preserves_the_exact_sdk_script(self):
        from unreal_assistant._assets import trusted_fragment

        source = ("// Boot once\r\n(async () => {\n"
                  'const note = "本地 </script><script> text";\n'
                  "await import('./host.js');\n})();")
        bridge = Mock()
        bridge.bootstrap_script.return_value = source
        html = trusted_fragment(bridge, ["assets/local.css"]).replace("\r", "").replace("\n", "")
        self.assertEqual(html.count("</script>"), 1)
        self.assertNotIn("eval(", html)
        self.assertIn("document.head.appendChild(boot)", html)
        restored, _ = json.JSONDecoder().raw_decode(html.split("boot.textContent=", 1)[1])
        self.assertEqual(restored, source)

    def test_invalid_identity_or_foreign_pid_never_opens(self):
        for value in (None, "", "bad", str(uuid4())[:8], uuid4().hex, str(UUID(int=0))):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                self.server.instance_id = value
                self.show()
        self.server.instance_id = uuid4()
        for name in ("host_pid", "pid", "process_id"):
            with self.subTest(field=name), self.assertRaises(RuntimeError):
                assistant.show(
                    self.archive, SimpleNamespace(**vars(self.server), **{name: os.getpid() + 1})
                )
        self.server.is_running = False
        with self.assertRaises(RuntimeError):
            self.show()
        self.library.open_packaged_dock.assert_not_called()
        self.assertFalse(self.bridges)

    def test_live_context_and_handler_invalidate_on_process_or_uuid_change(self):
        self.server.pid = os.getpid()
        handler = self.show()
        (first,) = self.bridges
        with patch("os.getpid", return_value=os.getpid() + 1):
            self.assertIsNone(first.read_context().instance_id)
        self.server.instance_id = str(uuid4())
        self.assertIsNone(first.read_context().instance_id)
        self.assertIn("error", json.loads(handler.handle_dock_call("assistant.ready", "{}")))
        self.assertIsNot(handler, self.show())
        first.close.assert_called_once()
        second = self.bridges[-1]
        self.server.is_running = False
        self.assertIsNone(second.read_context().instance_id)
        self.ue.register_slate_post_tick_callback.call_args.args[0](0.1)
        second.close.assert_called_once()

    def test_replaced_server_with_same_uuid_has_its_own_lifetime(self):
        old = self.show()
        tick = self.ue.register_slate_post_tick_callback.call_args.args[0]
        self.server = SimpleNamespace(**vars(self.server))
        self.assertIsNot(old, self.show())
        self.bridges[0].close.assert_called_once()
        self.library.is_packaged_dock_open.return_value = False
        tick(0.1)
        self.bridges[1].close.assert_not_called()
        self.assertIn("error", json.loads(old.handle_dock_call("assistant.ready", "{}")))
        self.ue.register_slate_post_tick_callback.call_args.args[0](0.1)
        self.bridges[1].close.assert_called_once()

    def test_only_contract_methods_receive_object_parameters(self):
        handler = self.show()
        reply = handler.handle_dock_call("assistant.submit", '{"intent":{"type":"read"}}')
        self.assertEqual(json.loads(reply), {"value": "ticket"})
        self.bridges[0].submit.assert_called_once_with(intent={"type": "read"})
        for method, params in (
            ("other", "{}"),
            ("assistant.ready", "[]"),
            ("assistant.submit", "bad"),
        ):
            with self.subTest(method=method):
                self.assertIn("error", json.loads(handler.handle_dock_call(method, params)))
        self.bridges[0].collect.side_effect = RuntimeError("sensitive")
        reply = handler.handle_dock_call("assistant.collect", "{}")
        self.assertNotIn("sensitive", reply)
        self.assertIn("error", json.loads(reply))

    def test_legacy_message_budget_never_raises_an_existing_lower_limit(self):
        self.show()
        session = self.bridges[-1].transport
        self.assertEqual(session.call({"type": "read"})["composer"]["imageBytes"], 1024 * 1024)
        assistant.close()
        del self.library.get_packaged_dock_message_limit
        self.show()
        session = self.bridges[-1].transport
        self.assertEqual(session.call({"type": "read"})["composer"]["imageBytes"], 32768)
        session.limit = 512
        self.assertEqual(session.call({"type": "read"})["composer"]["imageBytes"], 512)

    def test_read_deadline_is_local_to_one_call_and_dock_has_no_frame_input(self):
        self.show()
        bridge = self.bridges[0]
        self.assertFalse(hasattr(bridge.interface, "workbench_input_generation"))
        self.assertFalse(hasattr(bridge.interface, "stop_workbench_input"))
        with patch.object(_dock.time, "monotonic", side_effect=[100, 160, 200, 262]):
            bridge.interface.call({"type": "read"})
            self.assertEqual(bridge.transport.last_timeout, 2)
            with self.assertRaises(TimeoutError):
                bridge.interface.call({"type": "read"})
        bridge.interface.call({"type": "progress"})
        self.assertEqual(bridge.transport.last_timeout, 10)

    def test_dock_restricts_runtime_quotas_before_sdk_admission(self):
        mib = 1024 * 1024
        caps = {"imageBytes": mib, "maxImages": 12, "maxAttachments": 12,
                "totalAttachmentBytes": 12 * mib}
        for limit, image, count, files, total in (
            (65536, 32768, 1, 8, 32768),
            (2 * mib, mib, 1, 8, mib + 32768),
            (18 * mib, mib, 12, 12, 12 * mib),
        ):
            with self.subTest(limit=limit):
                result = _dock._dock_snapshot({"workbench": {"port": 9876}, "composer": caps.copy()}, limit)
                self.assertNotIn("workbench", result)
                self.assertEqual(result["composer"], {
                    "imageBytes": image, "maxImages": count, "maxAttachments": files,
                    "totalAttachmentBytes": total,
                })
        for value in (0, -1, True, None, "2", 1.5):
            result = _dock._dock_snapshot({"composer": {"maxImages": value}}, 2 * mib)
            self.assertEqual(result, {"composer": {"maxImages": 0}})
        reduced = {"imageBytes": 512, "maxImages": 0, "maxAttachments": 2, "totalAttachmentBytes": 256}
        self.assertEqual(_dock._dock_snapshot({"composer": reduced.copy()}, 65536)["composer"], reduced)
        self.show()
        session = self.bridges[-1].transport
        with self.assertRaises(ValueError):
            session._post("workbenchInput", {})
        self.library.get_packaged_dock_message_limit.assert_called_once()

    def test_wrong_digest_missing_modules_and_untrusted_filenames_fail_before_mount(self):
        self.archive.write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "digest"):
            self.show()
        for files in ({"host.js": b""}, {"assets/main.css": b""}):
            with self.subTest(files=files), self.assertRaises(ValueError):
                assistant.show(self.archive, self.server, self.pack(files))
        with self.assertRaises(ValueError):
            assistant.show(self.archive.with_name("other.zip"), self.server)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(self.archive, "a") as archive:
                archive.writestr("host.js", b"")
                archive.writestr("host.js", b"")
        _web._RELEASES[self.archive.name].sha256 = hashlib.sha256(
            self.archive.read_bytes()
        ).hexdigest()
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.show()
        self.assertFalse(self.bridges)
        self.library.open_packaged_dock.assert_not_called()

    def test_failed_open_or_tick_registration_releases_resources_and_allows_retry(self):
        with patch.object(self.library, "open_packaged_dock", return_value=None), self.assertRaises(RuntimeError):
            self.show()
        self.bridges[0].close.assert_called_once()
        self.ue.register_slate_post_tick_callback.side_effect = RuntimeError("Slate unavailable")
        with self.assertRaisesRegex(RuntimeError, "Slate"):
            self.show()
        self.bridges[1].close.assert_called_once()
        self.assertEqual(self.library.close_packaged_dock.call_count, 2)
        self.ue.register_slate_post_tick_callback.side_effect = None
        self.show()
        self.assertEqual(len(self.bridges), 3)

    def test_close_inside_slate_registration_releases_the_late_handle(self):
        def register_and_unload(callback):
            assistant.unregister()
            return 42

        self.ue.register_slate_post_tick_callback.side_effect = register_and_unload
        with self.assertRaisesRegex(RuntimeError, "closed"):
            self.show()
        self.ue.unregister_slate_post_tick_callback.assert_called_once_with(42)
        self.library.close_packaged_dock.assert_called_once()
        self.bridges[0].close.assert_called_once()

    def test_bridge_failure_releases_session_before_open(self):
        failed = Mock(side_effect=RuntimeError("bridge unavailable"))
        self.web_bridge.WebBridge = failed
        with self.assertRaisesRegex(RuntimeError, "bridge unavailable"):
            self.show()
        failed.call_args.args[3].close.assert_called_once()
        self.library.open_packaged_dock.assert_not_called()
        self.library.close_packaged_dock.assert_not_called()

    def test_registration_lost_during_bootstrap_releases_bridge_before_open(self):
        make_bridge = self.web_bridge.WebBridge

        def interrupted(*args, **kwargs):
            bridge = make_bridge(*args, **kwargs)
            self.server.is_running = False
            return bridge

        self.web_bridge.WebBridge = interrupted
        with self.assertRaisesRegex(RuntimeError, "adapter changed"):
            self.show()
        self.bridges[0].close.assert_called_once()
        self.library.open_packaged_dock.assert_not_called()
        self.library.close_packaged_dock.assert_not_called()

    def test_member_and_archive_limits_apply_even_to_correctly_pinned_bytes(self):
        members = {f"assets/{i}.js": b"" for i in range(511)}
        release = self.pack({"host.js": b"", "assets/main.css": b"", **members})
        with self.assertRaisesRegex(ValueError, "resource limits"):
            assistant.show(self.archive, self.server, release)
        self.archive.write_bytes(b"x" * (8 * 1024 * 1024 + 1))
        _web._RELEASES[self.archive.name].sha256 = hashlib.sha256(
            self.archive.read_bytes()
        ).hexdigest()
        with self.assertRaisesRegex(ValueError, "size"):
            self.show()
        self.library.open_packaged_dock.assert_not_called()
        self.assertFalse(self.bridges)

    def test_never_closes_a_dock_owned_elsewhere(self):
        self.library.is_packaged_dock_open.return_value = True
        with self.assertRaises(RuntimeError):
            self.show()
        assistant.close()
        self.library.close_packaged_dock.assert_not_called()
        self.assertFalse(self.bridges)

    def test_menu_updates_getter_and_stale_actions_are_inert(self):
        get_server = Mock(return_value=None)
        assistant.register_menu(self.archive, get_server)
        entry = self.menus.register.call_args.args[0]
        self.assertEqual((entry.menu, entry.title), ("LevelEditor.MainMenu.Tools", "DCC Buddy"))
        self.assertFalse(entry.can_execute(None))
        get_server.side_effect = RuntimeError("adapter unloading")
        self.assertFalse(entry.can_execute(None))
        entry.execute(None)
        self.assertFalse(self.bridges)
        assistant.register_menu(self.archive, lambda: self.server, self.release)
        self.menus.register.assert_called_once()
        self.assertTrue(entry.can_execute(None))
        entry.execute(None)
        entry.execute(None)
        self.library.open_packaged_dock.assert_called_once()
        assistant.unregister_menu()
        assistant.unregister_menu()
        self.menus.unregister_owner_by_name.assert_called_once_with(entry.owner)
        self.bridges[0].close.assert_not_called()
        assistant.close()
        assistant.register_menu(self.archive, lambda: self.server)
        self.assertFalse(entry.can_execute(None))
        entry.execute(None)
        self.library.open_packaged_dock.assert_called_once()

    def test_menu_failure_rolls_back_and_retry_succeeds(self):
        self.menus.find_menu.return_value = None
        with self.assertRaisesRegex(RuntimeError, "Tools menu"):
            assistant.register_menu(self.archive, lambda: self.server)
        self.menus.register.assert_not_called()
        self.menus.find_menu.return_value = object()
        self.menus.register.side_effect = RuntimeError("menu failed")
        with self.assertRaisesRegex(RuntimeError, "menu failed"):
            assistant.register_menu(self.archive, lambda: self.server)
        self.menus.unregister_owner_by_name.assert_called_once()
        self.menus.register.side_effect = None
        assistant.register_menu(self.archive, lambda: self.server)
        self.assertTrue(self.menus.register.call_args.args[0].can_execute(None))

    def test_plugin_shutdown_cleans_dock_even_when_unregistration_raises(self):
        hook = runpy.run_path(
            str(ROOT / "src/unreal_assistant/resources/Content/Python/dcc_buddy_unreal.py")
        )
        hook["startup"](self.archive, lambda: self.server)
        entry = self.menus.register.call_args.args[0]
        entry.execute(None)
        self.menus.unregister_owner_by_name.side_effect = RuntimeError("unloading menu")
        with self.assertRaisesRegex(RuntimeError, "unloading menu"):
            hook["shutdown"]()
        self.assertFalse(entry.can_execute(None))
        self.ue.unregister_slate_post_tick_callback.assert_called_once()
        self.library.close_packaged_dock.assert_called_once()
        self.bridges[0].close.assert_called_once()
        hook["shutdown"]()

    def test_unregistration_failure_does_not_leave_bridge_or_dock_live(self):
        handler = self.show()
        self.ue.unregister_slate_post_tick_callback.side_effect = RuntimeError("Slate retired")
        with self.assertRaisesRegex(RuntimeError, "Slate retired"):
            assistant.close()
        self.library.close_packaged_dock.assert_called_once()
        self.bridges[0].close.assert_called_once()
        self.assertIn("error", json.loads(handler.handle_dock_call("assistant.ready", "{}")))
        assistant.close()

    def test_main_thread_guard_precedes_any_editor_work(self):
        with ThreadPoolExecutor(max_workers=1) as worker:
            for action in (
                self.show,
                lambda: assistant.register_menu(self.archive, lambda: self.server),
                assistant.close,
                assistant.unregister_menu,
                assistant.unregister,
            ):
                with (
                    self.subTest(action=action),
                    self.assertRaisesRegex(RuntimeError, "main thread"),
                ):
                    worker.submit(action).result()
        self.menus.register.assert_not_called()
        self.library.open_packaged_dock.assert_not_called()

    def prepare_focus(self, verify):
        self.enterContext(patch.object(_dock, "resolve_dock_request", return_value=_web.WEB_RELEASE))
        self.enterContext(patch.object(_dock, "verified_assets", side_effect=verify))
        assistant.show(self.archive, self.server)
        self.assertIsNotNone(_dock._opening)
        self.assertFalse(self.bridges)
        return _dock._opening, self.ue.register_slate_post_tick_callback.call_args.args[0]

    def test_focus_verifies_off_thread_and_reflects_across_editor_ticks(self):
        workers = []
        reflected = []
        files = {"host.js": b"module", "assets/local.css": b"css"}

        def verify(path, release):
            workers.append(threading.current_thread())
            return files, ["assets/local.css"]

        class EditorAsset(Asset):
            def set_editor_property(self, name, value):
                reflected.append(threading.current_thread())
                super().set_editor_property(name, value)

        self.ue.AuroraViewDockAsset = EditorAsset
        pending, tick = self.prepare_focus(verify)
        assistant.show(self.archive, self.server)
        self.assertIs(_dock._opening, pending)
        pending.verified.result(timeout=5)
        self.assertEqual(len(workers), 1)
        self.assertIsNot(workers[0], threading.main_thread())
        self.assertFalse(reflected)
        with patch.object(_dock.time, "perf_counter", side_effect=[0.0, 1.0]):
            tick(0.016)
        self.assertEqual(len(pending.assets), 1)
        self.library.open_packaged_dock.assert_not_called()
        tick(0.016)
        tick(0.016)
        self.library.open_packaged_dock.assert_called_once()
        self.assertTrue(all(t is threading.main_thread() for t in reflected))
        mounted = self.library.open_packaged_dock.call_args.args[3]
        for asset in mounted:
            self.assertIs(asset.bytes, files[asset.relative_path])
        self.assertIsNone(_dock._opening)
        assistant.unregister()
        self.assertIsNone(_dock._worker)
        self.assertEqual(self.ue.unregister_slate_post_tick_callback.call_count, 2)

    def test_late_focus_result_cannot_revive_a_closed_or_replaced_owner(self):
        gate = threading.Event()
        started = threading.Event()

        def verify(path, release):
            started.set()
            gate.wait(5)
            return {"host.js": b"module"}, []

        pending, tick = self.prepare_focus(verify)
        try:
            self.assertTrue(started.wait(5))
            tick(0.016)
            assistant.close()
            self.assertIsNone(_dock._opening)
        finally:
            gate.set()
        pending.verified.result(timeout=5)
        assistant.show(self.archive, self.server)
        replacement = _dock._opening
        tick(0.016)
        self.assertIs(_dock._opening, replacement)
        replacement.verified.result(timeout=5)
        self.server.instance_id = str(uuid4())
        self.ue.register_slate_post_tick_callback.call_args.args[0](0.016)
        self.assertIsNone(_dock._opening)
        self.assertFalse(self.bridges)
        self.library.open_packaged_dock.assert_not_called()

    def test_focus_error_or_foreign_dock_never_gets_a_bridge(self):
        pending, tick = self.prepare_focus(ValueError("private path"))
        with self.assertRaises(ValueError):
            pending.verified.result(timeout=5)
        tick(0.016)
        self.assertIsNone(_dock._opening)
        self.ue.log_error.assert_called_once()
        self.assertNotIn("private path", str(self.ue.log_error.call_args))
        pending, tick = self.prepare_focus(lambda *_: ({"host.js": b"module"}, []))
        pending.verified.result(timeout=5)
        self.library.is_packaged_dock_open.return_value = True
        tick(0.016)
        self.assertFalse(self.bridges)
        self.library.close_packaged_dock.assert_not_called()
        self.library.open_packaged_dock.assert_not_called()

    def test_shutdown_during_asset_callback_removal_cannot_mount_late(self):
        pending, tick = self.prepare_focus(lambda *_: ({"host.js": b"module"}, []))
        pending.verified.result(timeout=5)
        self.ue.unregister_slate_post_tick_callback.side_effect = lambda _handle: assistant.unregister()
        tick(0.016)
        self.assertIsNone(_dock._opening)
        self.assertFalse(self.bridges)
        self.library.open_packaged_dock.assert_not_called()

    def test_slate_consistency_checks_are_first_immediate_then_at_most_5hz(self):
        self.show()
        tick = self.ue.register_slate_post_tick_callback.call_args.args[0]
        # One second at each simulated frame rate. The first tick samples
        # immediately and subsequent ticks should not poll the editor per frame.
        with patch.object(_dock.time, "monotonic") as clock:
            for start, hz in enumerate((60, 120, 240), 1):
                with self.subTest(hz=hz):
                    baseline = self.library.is_packaged_dock_open.call_count
                    for index in range(hz):
                        clock.return_value = start * 10 + index / hz
                        tick(1.0 / hz)
                        calls = self.library.is_packaged_dock_open.call_count - baseline
                        if index / hz < 0.2:
                            self.assertEqual(calls, 1)
                    self.assertEqual(calls, 5)
        self.bridges[0].transport.close.assert_not_called()

    def test_slate_consistency_close_is_immediate_after_the_interval(self):
        self.show()
        tick = self.ue.register_slate_post_tick_callback.call_args.args[0]
        bridge = self.bridges[0]
        with patch.object(_dock.time, "monotonic", return_value=10.0):
            tick(0.01)
            closed = bridge.transport.close.call_count
            self.server.is_running = False
            tick(0.01)
            self.assertEqual(bridge.transport.close.call_count, closed)
        with patch.object(_dock.time, "monotonic", return_value=10.25):
            tick(0.01)
        self.assertEqual(bridge.transport.close.call_count, closed + 1)

    def test_slate_replacement_never_closes_the_new_dock(self):
        first = self.show()
        first_tick = self.ue.register_slate_post_tick_callback.call_args.args[0]
        self.server = SimpleNamespace(**vars(self.server))
        second = self.show()
        second_tick = self.ue.register_slate_post_tick_callback.call_args.args[0]
        self.assertIsNot(first, second)
        self.bridges[0].transport.close.assert_called_once()

        with patch.object(_dock.time, "monotonic", return_value=20.0):
            first_tick(0.01)
            second_tick(0.01)
        self.bridges[1].transport.close.assert_not_called()
        self.assertIn("error", json.loads(first.handle_dock_call("assistant.ready", "{}")))
        self.assertNotIn("error", json.loads(second.handle_dock_call("assistant.ready", "{}")))

    def test_repeat_open_resets_the_consistency_clock_for_the_new_owner(self):
        self.show()
        first_tick = self.ue.register_slate_post_tick_callback.call_args.args[0]
        with patch.object(_dock.time, "monotonic", return_value=50.0):
            first_tick(0.01)
        self.server = SimpleNamespace(**vars(self.server))
        self.show()
        second_tick = self.ue.register_slate_post_tick_callback.call_args.args[0]
        self.library.is_packaged_dock_open.return_value = True
        baseline = self.library.is_packaged_dock_open.call_count
        with patch.object(_dock.time, "monotonic", return_value=50.01) as clock:
            first_tick(0.01)
            self.assertEqual(clock.call_count, 0)
            second_tick(0.01)
            self.assertEqual(clock.call_count, 1)
        self.assertEqual(self.library.is_packaged_dock_open.call_count, baseline + 1)
