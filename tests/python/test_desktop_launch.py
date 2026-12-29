"""Exercise Unreal's existing SDK bridge without an editor, registry lookup or application launch."""

import os
import re
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(ROOT / "src"), *sys.path]):
    from unreal_assistant import _dock


class DesktopLaunchTests(unittest.TestCase):
    def test_shared_sdk_owns_the_first_read_and_stops_after_pairing(self):
        try:
            from dcc_assistant_host import desktop
        except ImportError:
            self.skipTest("Requires the shared host SDK")
        if not hasattr(desktop, "request_launch"):
            self.skipTest("The installed SDK predates Desktop protocol activation")

        instance = str(uuid4())
        pid = os.getpid()
        server = SimpleNamespace(is_running=True, instance_id=instance, pid=pid)
        library = SimpleNamespace(get_packaged_dock_message_limit=lambda: 2 * 1024 * 1024)
        online = False
        requests = []

        def endpoint(**_):
            if not online:
                raise FileNotFoundError
            return 4321, "new-owner"

        def activate(*args):
            nonlocal online
            requests.append((threading.current_thread(), args))
            online = True
            return True

        def respond(operation, payload, **kwargs):
            if operation == "bootstrap":
                return {"grant": "a" * 64}
            self.assertEqual(operation, "getSnapshot")
            return {"agent": {"id": "agent"}, "sessions": [], "sessionId": None,
                    "messages": [], "runs": []}

        with (
            patch.dict(os.environ, DCC_BUDDY_LAUNCH_DESKTOP="1", DCC_BUDDY_AUTOSTART="0"),
            patch.object(desktop, "desktop_endpoint", side_effect=endpoint),
            patch.object(desktop, "request_launch", side_effect=activate),
            patch.object(desktop, "_start_packaged_service"),
            patch.object(desktop.DesktopSession, "_post", side_effect=respond),
            patch.object(os, "startfile", side_effect=AssertionError, create=True),
        ):
            bridge = _dock._make_bridge(library, server, pid, instance)
            try:
                script = bridge.bootstrap_script(packaged_document=True)
                nonce = re.search(r'const nonce = "([a-f0-9]{64})"', script)[1]
                self.assertTrue(bridge.ready(nonce))
                self.assertFalse(requests)

                def read():
                    ticket = bridge.submit({"type": "read"}, nonce)
                    self.assertTrue(ticket)
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        reply = bridge.collect(ticket, nonce)
                        if reply["status"] != "pending":
                            return reply
                        time.sleep(0.002)
                    self.fail("SDK read did not complete")

                self.assertTrue(read()["value"]["connected"])
                online = False
                self.assertEqual(read()["status"], "failed")
                self.assertEqual(len(requests), 1)
                self.assertIsNot(requests[0][0], threading.main_thread())
                self.assertEqual(requests[0][1], ("unreal", instance, pid))
            finally:
                bridge.close()
