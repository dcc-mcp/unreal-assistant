"""Exercise the actual native transport against an isolated, foreground loopback listener."""

import json
import os
import subprocess
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

PAIRING = b'{"data":{"state":"pairingRequired"},"ok":true,"version":1}'
FIRST = "00ab00cd-0001-4234-8abc-0123456789ef"
SECOND = "00ab00cd-0001-4234-8abc-0123456789f0"


class _Listener(BaseHTTPRequestHandler):
    timeout = 2

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        target = self.server
        target.requests.append((self.command, self.path, self.headers, self.rfile.read(length)))
        if len(target.requests) == 1:
            if target.mode in ("close", "destroy", "replace", "lost"):
                target.child.stdin.write(b"x\n")
                target.child.stdin.flush()
                time.sleep(0.1)
            if target.rotate:
                target.descriptor.write_text("{}", encoding="ascii")
            if target.mode == "timeout":
                time.sleep(2)
        try:
            self.send_response(target.status)
            self.send_header("Content-Type", target.content_type)
            if target.status == 302:
                self.send_header("Location", f"http://127.0.0.1:{target.server_port}/redirected")
            if target.status == 401:
                self.send_header("WWW-Authenticate", 'Basic realm="test"')
            self.send_header("Content-Length", str(len(target.body) + (target.mode == "truncated")))
            self.end_headers()
            self.wfile.write(target.body)
        except ConnectionError:
            # The native consumer can discard an error before reading the body.
            pass

    do_GET = do_POST


def verify_loopback(exe, temp):
    home = temp / "isolated profile"
    descriptor = home / "run/assistant-v1.json"
    descriptor.parent.mkdir(parents=True)
    env = dict(os.environ, CUEMESH_HOME=str(home), USERPROFILE=str(home))
    with HTTPServer(("127.0.0.1", 0), _Listener) as server:
        server.timeout = 0.02
        server.descriptor = descriptor
        route = f"http://127.0.0.1:{server.server_port}/assistant/v1"
        published = json.dumps({"endpoint": route, "version": 1})

        def run(mode, *, discovery=published, status=200, body=PAIRING, rotate=False,
                content_type="application/json", expected=()):
            if discovery is None:
                descriptor.unlink(missing_ok=True)
            else:
                descriptor.write_text(discovery, encoding="ascii")
            server.requests = []
            server.mode, server.status, server.body = mode, status, body
            server.rotate, server.content_type = rotate, content_type
            # No server thread. Reap this one console child even on a timeout.
            with subprocess.Popen([str(exe), mode], cwd=temp, env=env,
                                  stdin=subprocess.PIPE) as child:
                server.child = child
                try:
                    deadline = time.monotonic() + 7
                    while child.poll() is None:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(mode)
                        server.handle_request()
                    if child.returncode:
                        raise AssertionError(f"Native probe failed in {mode}, HTTP {status}")
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait()
            if len(server.requests) != len(expected):
                raise AssertionError(f"Unexpected request count in {mode}: {len(server.requests)}")
            for (method, path, headers, raw), instance_id in zip(server.requests, expected):
                if (method != "POST" or path != "/assistant/v1"
                        or headers.get("Host") != f"127.0.0.1:{server.server_port}"
                        or headers.get("Content-Type") != "application/json"
                        or any(name in headers for name in
                               ("Authorization", "Proxy-Authorization", "Cookie", "Origin", "Referer"))):
                    raise AssertionError("Unexpected destination or credentials")
                if json.loads(raw) != {
                    "version": 1, "operation": "status", "payload": {},
                    "instance": {"dccType": "unreal", "pid": child.pid, "instanceId": instance_id},
                }:
                    raise AssertionError("Unexpected native identity or operation")

        run("offline")
        for invalid in (None, "{}", published + (" " * 4096), published.replace('"version": 1', '"version": 2'),
                        published.replace("127.0.0.1", "localhost"), published.replace("http:", "https:"),
                        published.replace("127.0.0.1", "user@127.0.0.1"),
                        published.replace("/v1", "/v1?"), published.replace("/v1", "/v1#"),
                        published.replace("/v1", "/v1/")):
            run("reject", discovery=invalid)
        run("pairing", expected=(FIRST,))
        for status in (302, 401, 503):
            run("reject", status=status, expected=(FIRST,))
        for invalid in (b"", PAIRING + b"\x00", PAIRING + b" " * 4096,
                        PAIRING.replace(b"true", b"false"), PAIRING.replace(b'1}', b'2}'),
                        PAIRING.replace(b"pairingRequired", b"ready"),
                        PAIRING.replace(b'"state"', b'"grant":"unexpected","state"')):
            run("reject", body=invalid, expected=(FIRST,))
        run("reject", content_type="text/plain", expected=(FIRST,))
        run("reject", rotate=True, expected=(FIRST,))
        run("truncated", expected=(FIRST,))
        run("timeout", expected=(FIRST,))
        for mode in ("lost", "replace", "destroy"):
            run(mode, expected=(FIRST,))
        run("close", expected=(FIRST, SECOND))
    print("Native status POST, offline gating, rejected responses, cancellation and reopen passed.")
