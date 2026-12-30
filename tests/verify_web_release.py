"""Audit a real web ZIP, a staged UE 4.18 build and the UE5 SDK without sockets or UI."""

import argparse
import hashlib
import json
import os
import re
import secrets
import sys
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urljoin
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT / "scripts"), str(ROOT / "tests/python"), *sys.path]):
    import stage_ue418_assistant as native
    from test_unreal_assistant import fake_unreal

    import unreal_assistant as assistant
    from unreal_assistant import _assets, _web

ORIGIN = "https://assets.invalid/owned/"
WORKBENCH_VERSIONS = ("0.1.8", "0.1.9", "0.1.10", "0.1.11")


def check_graph(archive):
    """Check the known Vite module graph separately from the trust decision."""
    pin = _web.dock_release(archive)
    digest, files, css = _web.read_archive(archive, pin)
    with zipfile.ZipFile(archive) as package:
        assert package.testzip() is None and len(files) == len(package.infolist())
    assets, styles = _assets.verified_assets(archive, pin)
    assert css == styles and b"mountHostAssistant" in assets["host.js"]
    panel = native._panel_files(files)
    native_entry = _web._Entry()
    native_entry.feed(panel[native.PANEL].decode())
    assert native_entry.modules == ["./" + native.BRIDGE]
    assert native_entry.styles == ["./" + name for name in css]
    assert native_entry.references == native_entry.styles + native_entry.modules
    assert b"from './host.js'" in panel[native.BRIDGE]
    assert b"connect-src 'none'" in files["index.html"]
    assert b"base-uri 'none'" in files["index.html"]
    if pin.version in WORKBENCH_VERSIONS:
        assert len(assets) == 105 and len(files) == 112
        assert b"frame-src http://127.0.0.1:*;" in files["index.html"]
        assert b"frame-src 'none'" in panel[native.PANEL]
    entry = _web._Entry()
    entry.feed(files["index.html"].decode())
    reachable = {ref[2:] for ref in entry.references if not ref.endswith(".js")}
    # The native document loads host.js independently of the standalone entry.
    modules = ["host.js", *(ref[2:] for ref in entry.modules)]
    while modules:
        name = modules.pop()
        if name in reachable:
            continue
        reachable.add(name)
        code = assets[name].decode()
        # index resolves host.js against document.baseURI. Module specifiers
        # in the other chunks resolve relative to the importing module.
        base = (
            ORIGIN
            if "document.baseURI" in code and name.startswith("assets/index-")
            else ORIGIN + name
        )
        for spec in re.findall(r"""["']([^"'\s]+\.m?js)["']""", code):
            if not spec.startswith(("./", "../")):
                continue
            resolved = urljoin(base, spec)
            assert resolved.startswith(ORIGIN) and resolved[len(ORIGIN) :] in assets, (name, spec)
            modules.append(resolved[len(ORIGIN) :])
        for spec in re.findall(r"""new URL\(["']([^"']+)["'],\s*import\.meta\.url\)""", code):
            resolved = urljoin(ORIGIN + name, spec)
            assert resolved.startswith(ORIGIN) and resolved[len(ORIGIN) :] in assets, (name, spec)
            reachable.add(resolved[len(ORIGIN) :])
    for name in css:
        style = assets[name].decode()
        assert not re.search(r"@import\b", style, re.IGNORECASE)
        for raw in re.findall(r"url\s*\(([^)]+)\)", style, re.IGNORECASE):
            spec = raw.strip().strip("\"'")
            resolved = urljoin(ORIGIN + name, spec)
            assert spec.startswith("./") and resolved[len(ORIGIN) :] in assets, (name, spec)
            reachable.add(resolved[len(ORIGIN) :])
    assert reachable == set(assets), reachable.symmetric_difference(assets)
    if pin.version == "0.1.1":
        code = next(v for k, v in assets.items() if k.startswith("assets/host-"))
        for field in (b"handoffId", b"handoffTargetId", b"lastHandoff", b"contextId", b"recordId"):
            assert field in code, field
    print(f"{pin.version} {digest}: {len(files)} ZIP members, {len(assets)} local web assets")
    return files, assets


def check_plugin(root, archive, files, service_sha, pin=None):
    private = root / native.MODULE / "Private"
    marker = (root / "AssistantRelease.sha256").read_text().strip()
    release = assistant.web_release(archive, pin)
    assert marker == f"{release.sha256}  {archive.name}"
    expected = {native.DLL.as_posix(): native.sha256(root / native.DLL)}
    if service_sha:
        expected[(native.DLL.parent / "dcc-buddy-service.exe").as_posix()] = service_sha
    web = {**files, **native._panel_files(files)}
    expected.update(
        {
            (native.WEB / name).as_posix(): hashlib.sha256(content).hexdigest()
            for name, content in web.items()
        }
    )
    rows = (private / "AssistantFiles.inl").read_text().splitlines()
    manifest = dict(
        re.fullmatch(r'\{L"([^"]+)", "([a-f0-9]{64})"\},', line).groups() for line in rows
    )
    assert len(rows) == len(expected) and manifest == expected
    assert {
        p.relative_to(root / native.WEB).as_posix()
        for p in (root / native.WEB).rglob("*")
        if p.is_file()
    } == set(web)
    binaries = root / "Binaries/Win64"
    modules = json.loads((binaries / "UE4Editor.modules").read_bytes())
    assert (
        modules["BuildId"]
        and modules["Modules"][native.PLUGIN] == "UE4Editor-AuroraViewAssistant418.dll"
    )
    binary = (binaries / modules["Modules"][native.PLUGIN]).read_bytes()
    assert b"InitializeModule" in binary
    for name, sha in expected.items():
        assert native.sha256(root / name) == sha and sha.encode() in binary, name
    print(f"UE 4.18 build {modules['BuildId']}: {len(expected)} staged and compiled file hashes")


def check_dock(archive, assets, handoffs):
    """Use the SDK's real WebBridge and DesktopSession with a simulated broker."""
    from dcc_assistant_host import desktop

    with_workbench = assistant.web_release(archive).version in WORKBENCH_VERSIONS
    server = SimpleNamespace(instance_id=str(uuid4()), is_running=True, pid=os.getpid())
    local = {"dccType": "unreal", "instanceId": server.instance_id, "pid": server.pid}
    peer = {"dccType": "maya", "instanceId": str(uuid4()), "pid": server.pid + 1}
    label = {"label": "Maya 2024", "detail": "Example.ma"}
    target = dict(peer, **label, id=str(uuid4()))
    received, delivered = str(uuid4()), str(uuid4())
    digest = "b4" * 32
    origin = {"kind": "handoff", "clientId": peer["instanceId"], "contextId": "other", "recordId": received}
    incoming = dict(label, **origin, id=received, note="", sha256=digest, source=peer, target=local)
    last = dict(
        label,
        kind="handoff",
        clientId=server.instance_id,
        contextId="a",
        recordId=delivered,
        id=delivered,
        sha256=digest,
    )
    grant = secrets.token_hex(32)
    sent = []
    errors = []
    revoked = threading.Event()

    def respond(operation, payload):
        if operation == "bootstrap":
            return {"grant": grant, **({"handoffVersion": 1} if handoffs else {})}
        if operation == "getSnapshot":
            assert payload == {
                "sessionId": payload["sessionId"],
                **({"handoffVersion": 1} if handoffs else {}),
            }
            composer = {
                "skills": [{"id": "unreal-level", "label": "Level"}],
                "attachmentBytes": 4096,
                "imageBytes": 1048576,
            }
            if with_workbench:
                composer.update(maxImages=12, maxAttachments=12, totalAttachmentBytes=12 * 1048576)
            if handoffs:
                composer.update(
                    targets=[target], handoffs=[{**incoming, "note": "private", "body": "private"}]
                )
                if sent:
                    composer["lastHandoff"] = last
            return {
                "agent": {"id": "dcc-assistant"},
                "sessionId": payload["sessionId"],
                "sessions": [{"id": "a", "agent_id": "dcc-assistant"}],
                "messages": [],
                "runs": [],
                "composer": composer,
            }
        if operation == "open":
            return {"sessionId": "a"}
        if operation == "send":
            assert UUID(payload.pop("requestId")).version == 4
            sent.append(payload)
            if "handoffTargetId" in payload.get("context", {}):
                return {"status": "delivered", "handoffId": delivered, "sha256": digest}
            return {"status": "queued", "runKey": "test", "sessionId": "a"}
        if operation == "revoke":
            revoked.set()
            return {}
        raise AssertionError(operation)

    class Connection:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("127.0.0.1", 12345)

        def request(self, method, route, data, headers):
            try:
                message = json.loads(data)
                assert (method, route) == ("POST", "/assistant/v1")
                assert message["instance"] == local
                operation = message["operation"]
                if operation != "bootstrap":
                    assert headers["Authorization"] == "Bearer " + grant
                reply = respond(operation, message["payload"])
                self.body = json.dumps({"version": 1, "ok": True, "data": reply}).encode()
            except Exception as error:
                errors.append(error)
                raise

        def getresponse(self):
            return SimpleNamespace(status=200, read=lambda limit: self.body)

        def close(self):
            pass

    unreal = fake_unreal()
    with (
        patch.dict(sys.modules, {"unreal": unreal}),
        patch.object(desktop, "desktop_endpoint", return_value=12345),
        patch.object(desktop.http.client, "HTTPConnection", Connection),
    ):
        try:
            assistant.show(archive, server)
            assistant.show(archive, server)
            opened = unreal.AuroraViewDockLibrary.open_packaged_dock
            deadline = time.monotonic() + 10
            while not opened.called and time.monotonic() < deadline:
                unreal.register_slate_post_tick_callback.call_args.args[0](0.016)
                if unreal.log_error.called:
                    raise AssertionError("Unreal rejected the verified panel")
                time.sleep(0.002)
            opened.assert_called_once()
            _, fragment, _, mounted, methods, handler = opened.call_args.args
            assert {item.relative_path: bytes(item.bytes) for item in mounted} == assets
            assert methods == ["assistant.ready", "assistant.submit", "assistant.collect"]
            assert "window.auroraviewAssetBaseUrl" in fragment and server.instance_id in fragment
            # The CEF LoadString path removes line breaks from the HTML.
            flat = fragment.replace("\r", "").replace("\n", "")
            source, _ = json.JSONDecoder().raw_decode(flat.split("boot.textContent=", 1)[1])
            assert "mountHostAssistant" in source and "\n" in source
            nonce = re.search(r'const nonce = "([a-f0-9]{64})"', source)[1]

            def call(method, **args):
                params = json.dumps(dict(args, nonce=nonce))
                reply = handler.handle_dock_call("assistant." + method, params)
                assert grant not in reply
                return json.loads(reply)["value"]

            def invoke(action, *, rejected=False, **kwargs):
                ticket = call("submit", intent={"type": action, **kwargs})
                assert ticket
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    reply = call("collect", ticket=ticket)
                    if errors:
                        raise errors[0]
                    if reply["status"] != "pending":
                        assert reply["status"] == ("failed" if rejected else "ok"), action
                        return reply.get("value")
                    time.sleep(0.002)
                raise TimeoutError(action)

            assert call("ready")
            if archive.name in {"dcc-assistant-web-0.1.10.zip", "dcc-assistant-web-0.1.11.zip"}:
                # Even a shared SDK with link support must not advertise
                # native workbench actions in the packaged Unreal document.
                assert re.search(r"const linkActions\s*=\s*\[\s*\]", source)
                assert not re.search(r"^\s*workbenchInput,\s*$", source, re.MULTILINE)
                assert "linked: false" in source
                for action in ("revealFile", "selectObject"):
                    assert call("submit", intent={"type": "workbenchInput", "request": {"action": action}}) is None
            invoke("read")
            invoke("openSession", sessionId="a")
            view = invoke("read")
            assert view["canSend"]
            if with_workbench:
                assert view["composer"]["maxImages"] == 1
                assert view["composer"]["maxAttachments"] == 8
                assert view["composer"]["totalAttachmentBytes"] == 1048576 + 8 * 4096
                assert "workbench" not in view
            message = {"sessionId": "a", "text": "test"}
            if handoffs:
                assert view["composer"]["targets"] == [target]
                assert view["composer"]["handoffs"] == [incoming]
                empty = {"referenceSessionIds": [], "skillIds": [], "attachments": []}
                share = dict(empty, handoffTargetId=target["id"])
                receive = dict(
                    empty,
                    handoffId=received,
                    skillIds=["unreal-level"],
                    attachments=[
                        {
                            "encoding": "text",
                            "name": "local.txt",
                            "mimeType": "text/plain",
                            "data": "local",
                        }
                    ],
                )
                for forged in (
                    dict(share, **origin),
                    dict(share, handoffId=received),
                    dict(share, handoffTargetId=peer["instanceId"]),
                    dict(receive, referenceSessionIds=["other"]),
                ):
                    invoke("send", **message, context=forged, rejected=True)
                assert not sent
                invoke("send", **message, context=share)
                assert invoke("read")["composer"]["lastHandoff"] == last
                invoke("send", **message, context=receive)
                assert sent == [dict(message, context=share), dict(message, context=receive)]
            else:
                assert "targets" not in view["composer"]
                invoke("send", **message)
                assert sent == [message]
        finally:
            assistant.unregister()
        assert revoked.wait(5) and not errors
    print("UE5 SDK and mock dock passed:", "handoff v1" if handoffs else "legacy send")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--plugin", type=Path)
    parser.add_argument("--service-sha256")
    parser.add_argument("--sdk-wheel", required=True, type=Path)
    parser.add_argument("--sdk-sha256", required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O to enable test assertions")
    if native.sha256(args.sdk_wheel) != args.sdk_sha256:
        parser.error("SDK wheel digest mismatch")
    sys.path.insert(0, str(args.sdk_wheel.resolve()))
    files, assets = check_graph(args.archive)
    if args.plugin:
        check_plugin(args.plugin, args.archive, files, args.service_sha256)
    check_dock(args.archive, assets, assistant.web_release(args.archive).version != "0.1.0")
