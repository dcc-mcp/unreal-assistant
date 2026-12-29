"""Headless Win64 session tests. Run from an x64 MSVC developer shell with
python -B tests/ue418/session_test.py --engine-root <UE_4.18>
Only the Core and Json libraries are used. No editor startup, staging or browser.
"""

import argparse
import base64
import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
PRIVATE = HERE.parents[1] / "legacy/ue418/Source/AuroraViewAssistant418/Private"
INSTANCE = "00ab00cd-0001-4234-8abc-0123456789ef"
AGENT = "dcc-assistant"
LEVEL = "unreal-level"
READ = "assistant.read\t{}"
PROGRESS = {"sessionId": "a", "runKey": "run-1"}


def progress(**changes):
    return "assistant.progress\t" + wire({**PROGRESS, **changes})


CREATE = {"type": "createSession", "agentId": AGENT}
OPEN = {"type": "openSession", "sessionId": "a"}
SEND = {"type": "send", "sessionId": "a", "text": "检查 🌏\nlevel"}
CANCEL = {"type": "cancel", "sessionId": "a", "runKey": "run-1"}
COMPOSER = {"attachmentBytes": 4096, "imageBytes": 1048576,
            "skills": [{"id": LEVEL, "label": "Unreal level", "detail": "Inspect level"}]}
CONTEXT = {"referenceSessionIds": ["b"], "skillIds": [LEVEL], "attachments": [
    {"name": "说明.txt", "mimeType": "text/plain", "encoding": "text", "data": "双引号\" 🌏\n"},
    {"name": "image.png", "mimeType": "image/png", "encoding": "base64",
     "data": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aRuoAAAAASUVORK5CYII="},
]}
EMPTY_CONTEXT = {"referenceSessionIds": [], "skillIds": [], "attachments": []}
TARGET = "3a6186e4-6a6c-44c1-a89b-8845d06a7031"
INBOUND = "041dfe62-b406-403c-8fca-c039b50821bd"
OUTBOUND = "fff2a52c-d815-4442-9fc0-0827bea14785"
MAYA = {"dccType": "maya", "instanceId": "142aeb98-add5-4807-9e25-b8ac77cdf490", "pid": 123}
PEER = {**MAYA, "id": TARGET, "label": "Maya 2024 · PID 123", "detail": "Scene.ma · 142aeb98"}
OTHER_UE = {"dccType": "unreal", "instanceId": INSTANCE[:-1] + "0", "pid": 345,
            "id": "f8208987-ed6b-49e1-a4b9-b4c199b941eb", "label": "Unreal · PID 345",
            "detail": "Other level · 00ab00cd"}
LAST = {"id": OUTBOUND, "label": PEER["label"], "detail": PEER["detail"], "sha256": "a1" * 32}
DELIVERED = {"status": "delivered", "handoffId": OUTBOUND, "sha256": LAST["sha256"]}
VERSION = {"handoffVersion": 1}
NOTE = "🌏" * 512  # Exactly 2,048 UTF-8 bytes.


def compile_driver(engine, directory, no_listen=False):
    version = json.loads((engine / "Build/Build.version").read_text(encoding="utf-8-sig"))
    if (version["MajorVersion"], version["MinorVersion"]) != (4, 18):
        raise ValueError("Requires UE 4.18")
    source = engine / "Source"
    includes = [source, source / "Runtime/Launch/Public", PRIVATE]
    for module in ("Core", "Json"):
        public = source / "Runtime" / module / "Public"
        includes.append(public)
        includes.extend(path for path in public.iterdir() if path.is_dir())
    defines = ("WIN32=1", "PLATFORM_WINDOWS=1", "WINVER=0x0601", "_WIN32_WINNT=0x0601",
               "UNICODE", "_UNICODE", "UE_BUILD_DEVELOPMENT=1", "WITH_EDITOR=1",
               "WITH_EDITORONLY_DATA=1", "WITH_ENGINE=1", "WITH_COREUOBJECT=1",
               "WITH_UNREAL_DEVELOPER_TOOLS=1", "WITH_PLUGIN_SUPPORT=1", "UE_BUILD_MINIMAL=0",
               "IS_MONOLITHIC=0", "IS_PROGRAM=0", "UE_EDITOR=1", "UE_GAME=0", "UE_SERVER=0",
               "CORE_API=__declspec(dllimport)", "JSON_API=__declspec(dllimport)", "WITH_SERVER_CODE=1")
    libs = engine / "Intermediate/Build/Win64/UE4Editor/Development"
    driver = directory / "session_driver.exe"
    session = PRIVATE / "AssistantSession.cpp"
    transport = ["winhttp.lib"]
    if no_listen:
        # Shadow only the transport include beside an unmodified source copy.
        session = Path(shutil.copyfile(session, directory / session.name))
        shutil.copyfile(HERE / "fixture_transport.h", directory / "AssistantLoopback.h")
        transport = []
    subprocess.run(["cl.exe", "/nologo", "/std:c++14", "/W4", "/bigobj", "/MD", "/GR-",
                    "/D_HAS_EXCEPTIONS=0", *("/I" + str(path) for path in includes),
                    *("/D" + value for value in defines), str(session),
                    str(HERE / "session_driver.cpp"), *transport, str(libs / "UE4Editor-Core.lib"),
                    str(libs / "UE4Editor-Json.lib"), "/Fe:" + str(driver)],
                   cwd=directory, check=True, timeout=60)
    return driver


def wire(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def dispatch(intent):
    return "assistant.dispatch\t" + (wire(intent) if isinstance(intent, dict) else intent)


def receipt(status="running"):
    return {"runKey": "run-1", "sessionId": "a", "status": status}


def snapshot(selected=None, status=None):
    return {
        "agent": {"id": AGENT, "name": "DCC Assistant", "debug": "internal-only"},
        "sessions": [{"id": name, "agent_id": AGENT, "updated_at": "2026-12-12T12:00:00Z",
                      "title": "对话 B" if name == "b" else None, "log": "internal-only"} for name in ("a", "b")],
        "sessionId": selected,
        "messages": ([{"role": "user", "id": "msg1", "content": SEND["text"], "log": "internal-only"}]
                     if selected else []),
        "after": 27, "runs": [receipt(status)] if status else [],
        "composer": {**COMPOSER, "private": "internal-only"}, "log": "internal-only",
    }


def workspace_snapshot(selected=None, status=None, workspace=None, attempt=None):
    value = snapshot(selected, status)
    if workspace is not None:
        value["workspace"] = workspace
    if attempt is not None and value.get("runs"):
        value["runs"][-1]["attempt"] = attempt
    return value


WORKSPACE = {"supported": True}
WORKSPACE_SELECTED = {"supported": True,
                      "selected": {"id": "3f8b4f02-5f1a-4b6e-9d2c-1a2b3c4d5e6f",
                                   "label": "项目A"}}


@dataclass
class Step:
    operation: str
    data: object = None
    payload: object = None
    status: int = 200
    mode: str = ""
    elapsed_ms: int = 0
    expected_timeout: int = 0


def reply(step, pid, tokens, index):
    data = step.data(pid) if callable(step.data) else step.data
    if step.operation == "bootstrap" and data is None:
        tokens[index] = secrets.token_hex(32)
        expires = datetime.now(UTC) + timedelta(minutes=30)
        if step.mode == "offset":
            expires = expires.astimezone(timezone(timedelta(hours=8)))
        data = {"grant": tokens[index], "expiresAt": expires.isoformat(timespec="microseconds")}
        if step.mode == "handoff":
            data.update(VERSION)
        if step.mode == "wrong-version":
            data["handoffVersion"] = True
    if step.mode == "echo":
        data = {**snapshot(), "agent": {"id": AGENT, "name": next(iter(tokens.values()))}}
    if step.status != 200:
        return wire({"version": 1, "ok": False,
                     "error": {"code": step.mode or "unauthorized", "message": "internal-only"}}).encode()
    return data if isinstance(data, bytes) else wire({"version": 1, "ok": True, "data": data}).encode()


class Listener(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *args):
        pass

    def do_POST(self):
        server = self.server
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        index = len(server.requests)
        server.requests.append((self.command, self.path, self.headers, raw))
        if index >= len(server.steps):
            self.send_error(400)
            return
        step = server.steps[index]
        body = reply(step, server.child.pid, server.tokens, index)
        if step.mode == "rotate":
            other = server.descriptor.with_suffix(".new")
            other.write_bytes(server.descriptor.read_bytes())
            other.replace(server.descriptor)
        if step.mode == "interrupt":
            server.child.stdin.write(b"x\n")
            server.child.stdin.flush()
            # A cancelled client should close without waiting for a response.
            self.connection.settimeout(1.2)
            try:
                server.interrupted = self.connection.recv(1) == b""
            except ConnectionResetError:
                server.interrupted = True
            except TimeoutError:
                server.interrupted = False
            return
        if step.mode == "stall":
            time.sleep(1.9)
        try:
            self.send_response(step.status)
            self.send_header("Content-Type", "text/plain" if step.mode == "type" else "application/json")
            self.send_header("Set-Cookie", "ignored=1")
            if step.status == 307:
                self.send_header("Location", f"http://127.0.0.1:{server.server_port}/redirected")
            if step.mode != "no-length":
                self.send_header("Content-Length", str(len(body) + (step.mode == "truncated")))
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            pass

    do_GET = do_POST


def check_requests(server):
    expected = [step.operation for step in server.steps]
    actual = [json.loads(raw)["operation"] if raw else method for method, _, _, raw in server.requests]
    assert actual == expected, (actual, expected)
    token = None
    request_ids = set()
    for index, (method, path, headers, raw) in enumerate(server.requests):
        step = server.steps[index]
        assert (method, path) == ("POST", "/assistant/v1")
        assert headers["Host"] == f"127.0.0.1:{server.server_port}"
        assert headers["Content-Type"] == "application/json"
        assert not any(name in headers for name in ("Origin", "Referer", "Cookie", "Proxy-Authorization"))
        if step.operation == "bootstrap":
            assert "Authorization" not in headers
            token = server.tokens.get(index)
        else:
            assert token and headers.get_all("Authorization") == ["Bearer " + token]
        check_envelope(step, raw, server.child.pid, server.tokens, request_ids)


def check_envelope(step, raw, pid, tokens, request_ids):
    assert len(raw) <= 2 * 1024 * 1024
    assert all(value.encode() not in raw for value in tokens.values())
    body = json.loads(raw.decode("utf-8"))
    if step.operation == "send":
        key = body["payload"].pop("requestId")
        assert uuid.UUID(key).version == 4 and str(uuid.UUID(key)) == key and key not in request_ids
        request_ids.add(key)
    assert body == {"version": 1, "operation": step.operation, "payload": step.payload or {},
                    "instance": {"dccType": "unreal", "pid": pid, "instanceId": INSTANCE}}


def exercise_pipes(exe, env, steps, calls):
    script = exe.parent / "calls.txt"
    script.write_bytes(("\n".join(calls) + "\n").encode())
    tokens = {}
    with subprocess.Popen([str(exe), str(script), "-ansimalloc", "-unattended"], env=env,
                          cwd=exe.parent, creationflags=subprocess.CREATE_NO_WINDOW,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            replies = b"".join(f"{step.elapsed_ms}\t{step.status}\t".encode() + reply(step, child.pid, tokens, i)
                               + b"\n" for i, step in enumerate(steps))
            output, _ = child.communicate(replies, timeout=20)
            assert child.returncode == 0, child.returncode
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    requests, views = [], []
    for line in output.splitlines():
        (requests if line.startswith(b"@") else views).append(line)
    assert len(requests) == len(steps), (len(requests), len(steps))
    token = ""
    ids = set()
    for index, request in enumerate(requests):
        grant, timeout, raw = request[1:].split(b"\t", 2)
        step = steps[index]
        if step.expected_timeout:
            assert int(timeout) == step.expected_timeout, (step, timeout)
        if step.operation in ("chooseWorkspace", "clearWorkspace"):
            assert int(timeout) >= 60000, timeout
        if step.operation == "bootstrap":
            token = tokens[index]
            assert not grant
        else:
            assert grant == token.encode()
        check_envelope(step, raw, child.pid, tokens, ids)
    return check_views(b"\n".join(views), calls, tokens, child.pid)


def exercise(exe, env, steps, calls):
    with HTTPServer(("127.0.0.1", 0), Listener) as server, tempfile.TemporaryFile() as output:
        server.timeout = 0.02
        server.steps, server.requests, server.tokens = steps, [], {}
        server.descriptor = Path(env["CUEMESH_HOME"]) / "run/assistant-v1.json"
        server.descriptor.parent.mkdir(exist_ok=True, parents=True)
        server.descriptor.write_text(wire({"version": 1, "endpoint":
                                           f"http://127.0.0.1:{server.server_port}/assistant/v1"}), encoding="ascii")
        script = exe.parent / "calls.txt"
        script.write_bytes(("\n".join(calls) + "\n").encode())
        with subprocess.Popen([str(exe), str(script), "-ansimalloc", "-unattended"], env=env,
                              cwd=exe.parent, creationflags=subprocess.CREATE_NO_WINDOW,
                              stdin=subprocess.PIPE, stdout=output) as child:
            server.child = child
            try:
                deadline = time.monotonic() + 12
                while child.poll() is None:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Native session driver did not exit")
                    server.handle_request()
                if child.returncode:
                    raise AssertionError(f"Driver exited with {child.returncode:#x} after {len(server.requests)} requests")
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
        check_requests(server)
        if any(step.mode == "interrupt" for step in steps):
            assert server.interrupted
        output.seek(0)
        return check_views(output.read(), calls, server.tokens, server.child.pid)


def check_views(raw, calls, tokens, pid):
    assert b"internal-only" not in raw and all(t.encode() not in raw for t in tokens.values())
    rows = []
    for index, line in enumerate(raw.splitlines()):
        try:
            rows.append(False if line == b"-" else json.loads(line))
        except ValueError as exc:
            raise AssertionError(f"Malformed view {index}, {len(line)} bytes of {len(raw)} total") from exc
    assert len(rows) == len(calls) - calls.count("close")
    for row in rows:
        if isinstance(row, dict):
            for packet in row.get("composer", {}).get("handoffs", []):
                assert packet["target"] == {"dccType": "unreal", "instanceId": INSTANCE, "pid": pid}
                assert packet["note"] == ""
    return rows


def handoff_cases(case, boot, initial, opened, selected, revoke):
    def local(pid):
        return {"dccType": "unreal", "instanceId": INSTANCE, "pid": pid}

    def incoming(pid):
        return {**LAST, "id": INBOUND, "note": NOTE, "source": MAYA, "target": local(pid)}

    def projected(pid):
        return {**COMPOSER, "targets": [PEER, OTHER_UE], "handoffs": [{**incoming(pid), "note": ""}],
                "lastHandoff": LAST}

    def private(pid):
        hidden = {"secret": "internal-only"}
        own = {**PEER, **local(pid), "id": INSTANCE}
        item = {**incoming(pid), **hidden, "source": {**MAYA, **hidden},
                "target": {**local(pid), **hidden}}
        return {"targets": [own, {**PEER, **hidden}, OTHER_UE], "handoffs": [item],
                "lastHandoff": {**LAST, **hidden}}

    def view(extra):
        def response(pid):
            patch = extra(pid) if callable(extra) else extra
            return {**snapshot("a"), "composer": {**COMPOSER, **patch}}

        return Step("getSnapshot", response, {"sessionId": "a", **VERSION})

    def intent(context, text=SEND["text"]):
        return dispatch({**SEND, "text": text, "context": context})

    def sent(context, text=SEND["text"], data=None, **options):
        if data is None:
            data = DELIVERED if "handoffTargetId" in context else receipt("queued")
        return Step("send", data, {"sessionId": "a", "text": text, "context": context},
                    **options)

    negotiated = Step("bootstrap", mode="handoff")
    unselected = {**snapshot(), "composer": {**COMPOSER, "targets": [PEER], "lastHandoff": LAST}}
    start = [negotiated, Step("getSnapshot", unselected, VERSION), opened]
    prefix = [READ, dispatch(OPEN), READ]
    current = view(private)
    share = {**EMPTY_CONTEXT, "handoffTargetId": TARGET}
    receive = {**EMPTY_CONTEXT, "handoffId": INBOUND}
    with_skill = {**receive, "skillIds": [LEVEL]}
    with_file = {**with_skill, "attachments": CONTEXT["attachments"][:1]}
    same_host = {**share, "handoffTargetId": OTHER_UE["id"]}
    rows = case([*start, current, sent(share, NOTE), current, sent(with_skill), current,
                 sent(with_file), current, sent(same_host), revoke],
                [*prefix, intent(share, NOTE), READ, intent(with_skill), READ, intent(with_file),
                 READ, intent(same_host), "close"])
    assert rows[0]["composer"] == {**COMPOSER, "targets": [PEER]}
    assert all(rows[i] is None for i in (3, 5, 7, 9))
    for row in rows[2:9:2]:
        composer = row["composer"]
        pid = composer["handoffs"][0]["target"]["pid"]
        assert composer == projected(pid)

    # Source context IDs belong to the other editor. Only the outgoing
    # receipt's context must match the local selection.
    origin = {"clientId": MAYA["instanceId"], "contextId": "source_session-7",
              "recordId": INBOUND, "kind": "handoff"}
    receipt_ids = {"clientId": INSTANCE, "contextId": "a", "recordId": OUTBOUND, "kind": "handoff"}

    def identified(pid):
        packet = {**incoming(pid), **origin, "note": "", "body": "internal-only"}
        return {"targets": [{**PEER, **origin}], "handoffs": [packet],
                "lastHandoff": {**LAST, **receipt_ids, "transcript": "internal-only"}}

    forged = []
    for key, value in origin.items():
        forged.extend((intent({**receive, key: value}), intent({**share, key: value}),
                       intent({**EMPTY_CONTEXT, key: value}),
                       dispatch({**SEND, "context": receive, key: value})))
    forged.extend((intent({**receive, "handoffId": origin["clientId"]}),
                   intent({**receive, "handoffId": origin["contextId"]}),
                   intent({**receive, "handoffId": receipt_ids["recordId"]}),
                   intent({**receive, "attachments": CONTEXT["attachments"][1:]}),
                   intent({**with_file, "referenceSessionIds": ["b"]})))
    rows = case([*start, view(identified), sent(with_file), view(identified), sent(receive), revoke],
                [*prefix, *forged, intent(with_file), READ, intent(receive), "close"])
    assert rows[3:3 + len(forged)] == [False] * len(forged)
    assert rows[-3] is None and rows[-1] is None
    for row in (rows[2], rows[-2]):
        composer = row["composer"]
        pid = composer["handoffs"][0]["target"]["pid"]
        assert composer == {**COMPOSER, "targets": [PEER],
                            "handoffs": [{**incoming(pid), **origin, "note": ""}],
                            "lastHandoff": {**LAST, **receipt_ids}}

    def partial(pid):
        return {"handoffs": [{**incoming(pid), "note": "", "clientId": MAYA["instanceId"]}],
                "lastHandoff": {**LAST, "kind": "handoff"}}

    rows = case([*start, view(partial), revoke], [*prefix, "close"])
    packet = rows[2]["composer"]["handoffs"][0]
    assert packet == {**incoming(packet["target"]["pid"]), "note": "", "clientId": MAYA["instanceId"]}
    assert rows[2]["composer"]["lastHandoff"] == {**LAST, "kind": "handoff"}
    print("Read-only origin IDs, empty notes, local text and Skill, and unchanged wire selectors passed.")

    invalid = [
        {**share, "handoffId": INBOUND}, {**share, "target": MAYA},
        {**receive, "source": MAYA}, {**receive, "sha256": LAST["sha256"]},
        {**share, "referenceSessionIds": ["b"]}, {**share, "skillIds": [LEVEL]},
        {**share, "attachments": CONTEXT["attachments"][:1]},
        {**share, "attachments": CONTEXT["attachments"][1:]},
        {**receive, "referenceSessionIds": ["b"]},
        {**with_skill, "attachments": CONTEXT["attachments"]},
        {**receive, "skillIds": ["maya-scene"]}, {**EMPTY_CONTEXT, "handoffID": INBOUND},
        {**EMPTY_CONTEXT, "handoff_target_id": TARGET},
    ]
    for key, allowed, other in (("handoffTargetId", TARGET, INBOUND), ("handoffId", INBOUND, TARGET)):
        invalid.extend({**EMPTY_CONTEXT, key: value} for value in (
            None, True, 12, {}, [], "", allowed[:8], allowed.upper(), other, OUTBOUND,
            MAYA["instanceId"], INSTANCE, str(uuid.uuid4()),
        ))
    blocked = [intent(item) for item in invalid] + [intent(share, NOTE + "x")]
    rows = case([*start, current, sent(receive), revoke],
                [*prefix, *blocked, intent(receive), "close"])
    assert rows[3:-1] == [False] * len(blocked) and rows[-1] is None

    # The same display identity can reappear under a different grant. Only
    # the latest server-assigned selector can authorize a send.
    new = str(uuid.uuid4())
    replaced = view({"targets": [{**PEER, "id": new}], "handoffs": []})
    changed = {**share, "handoffTargetId": new}
    rows = case([*start, current, replaced, sent(changed), view({}), sent(CONTEXT), revoke],
                [*prefix, READ, intent(share), intent(receive), intent(changed), READ,
                 intent(changed), intent(receive), intent(CONTEXT), "close"])
    assert rows[3]["composer"]["handoffs"] == [] and "lastHandoff" not in rows[3]["composer"]
    assert rows[4:7] == [False, False, None]
    assert rows[7]["composer"] == COMPOSER and rows[8:] == [False, False, None]
    print("Read-only handoff projection, explicit sends, isolation and selector rotation passed.")

    def malformed(pid):
        row = incoming(pid)
        nil = str(uuid.UUID(int=0))
        for collection in ("targets", "handoffs"):
            for value in (None, {}, ["bad"]):
                yield {collection: value}
        yield {"targets": [PEER] * 8}
        yield {"handoffs": [row] * 17}
        yield {"targets": [PEER, {**OTHER_UE, "id": TARGET}]}
        yield {"handoffs": [row, row]}
        yield {"targets": [PEER], "handoffs": [{**row, "id": TARGET}]}
        for change in ({"id": nil}, {"id": "short"}, {"label": 123}, {"detail": None}):
            yield {"targets": [{**PEER, **change}]}
            yield {"handoffs": [{**row, **change}]}
            yield {"lastHandoff": {**LAST, **change}}
        yield {"targets": [PEER, {**PEER, "id": OTHER_UE["id"]}]}
        yield {"targets": [{**PEER, "id": TARGET.upper()}]}
        yield {"targets": [{**PEER, "label": "    "}]}
        yield {"targets": [{**PEER, "pid": pid}]}
        yield {"targets": [{**PEER, "instanceId": INSTANCE}]}
        for change in ({"instanceId": nil}, {"instanceId": INSTANCE[:8]},
                       {"instanceId": INSTANCE + "1"}, {"dccType": "Maya"}, {"dccType": "tool"},
                       {"pid": "123"}, {"pid": 0}, {"pid": -1}, {"pid": 1.5}, {"pid": 2**32}):
            yield {"targets": [{**PEER, **change}]}
            yield {"handoffs": [{**row, "source": {**MAYA, **change}}]}
        for target in (None, {**local(pid), "pid": pid + 1}, {**local(pid), "dccType": "maya"},
                       {**local(pid), "instanceId": OTHER_UE["instanceId"]}):
            yield {"handoffs": [{**row, "target": target}]}
        yield {"handoffs": [{**row, "source": local(pid)}]}
        yield {"handoffs": [{**row, "source": {**MAYA, "pid": pid}}]}
        yield {"handoffs": [{**row, "source": {**MAYA, "instanceId": INSTANCE}}]}
        yield {"handoffs": [{**row, "note": NOTE + "x"}]}
        yield {"handoffs": [{**row, "note": 1}]}
        yield {"handoffs": [{**row, **origin, "clientId": INSTANCE}]}
        yield {"handoffs": [{**row, **origin, "recordId": OUTBOUND}]}
        yield {"lastHandoff": {**LAST, **receipt_ids, "clientId": MAYA["instanceId"]}}
        yield {"lastHandoff": {**LAST, **receipt_ids, "contextId": "b"}}
        yield {"lastHandoff": {**LAST, **receipt_ids, "recordId": INBOUND}}
        for change in ({"clientId": "142aeb98"}, {"contextId": ""}, {"contextId": False},
                       {"contextId": "../other"}, {"contextId": "s" * 101}, {"recordId": None},
                       {"kind": "Handoff"}, {"kind": "tool"}, {"kind": 1}, {"clientID": INSTANCE}):
            yield {"handoffs": [{**row, **change}]}
            yield {"lastHandoff": {**LAST, **change}}
        for value in (None, "a" * 63, "a" * 65, "g" * 64):
            yield {"handoffs": [{**row, "sha256": value}]}
            yield {"lastHandoff": {**LAST, "sha256": value}}

    # A failed read cannot leave the previous selector set active.
    @lru_cache(maxsize=1)
    def invalid_rows(pid):
        return tuple(malformed(pid))

    failures = [view(lambda pid, i=i: invalid_rows(pid)[i]) for i, _ in enumerate(invalid_rows(1234))]
    rows = case([*start, current, *failures, view({}), sent(EMPTY_CONTEXT), revoke],
                [*prefix, *([READ, intent(share), intent(receive)] * len(failures)),
                 READ, intent(EMPTY_CONTEXT), "close"])
    assert rows[3:-2] == [False] * (3 * len(failures))
    assert rows[-2]["composer"] == COMPOSER and rows[-1] is None

    def limits(pid):
        targets = [{**PEER, "id": str(uuid.uuid4()), "instanceId": str(uuid.uuid4()), "pid": pid + i + 1}
                   for i in range(7)]
        items = [{**incoming(pid), "id": str(uuid.uuid4())} for _ in range(16)]
        return {"targets": targets, "handoffs": items}

    rows = case([*start, view(limits), revoke], [*prefix, "close"])
    assert len(rows[2]["composer"]["targets"]) == 7
    assert len(rows[2]["composer"]["handoffs"]) == 16
    print("Handoff peer, digest, identity, array and note boundaries passed.")

    # No grant opt-in means no wire extension, even if a snapshot contains
    # unnegotiated fields. A new grant never inherits the old version or IDs.
    legacy = Step("getSnapshot", current.data, {"sessionId": "a"})
    for old_boot in (boot, Step("bootstrap", mode="wrong-version")):
        rows = case([old_boot, initial, opened, legacy, sent(CONTEXT), revoke],
                    [*prefix, intent(share), intent(receive), intent(CONTEXT), "close"])
        assert rows[2]["composer"] == COMPOSER and rows[3:] == [False, False, None]
    expired = Step("getSnapshot", payload=current.payload, status=401)
    rows = case([*start, current, expired, boot, initial, opened, selected, sent(CONTEXT), revoke],
                [*prefix, *prefix, intent(share), intent(receive), intent(CONTEXT), "close"])
    assert rows[3]["sessionId"] is None and rows[5]["composer"] == COMPOSER
    assert rows[6:] == [False, False, None]
    old = snapshot("a")
    del old["composer"]
    ordinary = Step("send", receipt(), {"sessionId": "a", "text": SEND["text"]})
    rows = case([*start, current, Step("getSnapshot", old, current.payload), ordinary, revoke],
                [*prefix, READ, intent(share), intent(receive), dispatch(SEND), "close"])
    assert "composer" not in rows[3] and rows[4:] == [False, False, None]
    for context in (share, receive):
        unavailable = sent(context, status=409, mode="instance_unavailable")
        rows = case([*start, current, unavailable, view({}), sent(CONTEXT), revoke],
                    [*prefix, intent(context), intent(context), READ, intent(context), intent(CONTEXT), "close"])
        assert rows[3:5] == [False, False] and rows[5]["composer"] == COMPOSER
        assert rows[6:] == [False, None]
    unavailable = Step("getSnapshot", payload=current.payload, status=409, mode="instance_unavailable")
    rows = case([*start, current, sent(share, status=409, mode="instance_unavailable"), unavailable, revoke],
                [*prefix, intent(share), READ, READ, intent(share), "close"])
    assert rows[3:] == [False] * 4
    for change in ("generation", "missing", "pid", "uuid", "stop"):
        rows = case([*start, current, revoke],
                    [*prefix, change, intent(share), intent(receive), READ, "close"])
        assert rows[3:] == [False] * 4
    print("Handoff negotiation, legacy requests, registration loss and grant reset passed.")

    # A delivery never returns a model run or grants a new inbound selector.
    failures = [receipt(), {**DELIVERED, "status": "queued"}, {**DELIVERED, "handoffId": "short"},
                {**DELIVERED, "sha256": "z" * 64}, {**DELIVERED, "runKey": "run-1"}]
    steps = [*start]
    calls = prefix[:2]
    for bad in failures:
        steps.extend((current, sent(share, data=bad)))
        calls.extend((READ, intent(share), intent(share)))
    steps.extend((current, sent(receive, data=DELIVERED), current, sent(share),
                  view({"lastHandoff": LAST}), sent(CONTEXT), revoke))
    calls.extend((READ, intent(receive), READ, intent(share), READ, intent({**receive, "handoffId": OUTBOUND}),
                  intent(CONTEXT), "close"))
    rows = case(steps, calls)
    for index in range(len(failures)):
        assert rows[3 + index * 3:5 + index * 3] == [False, False]
    assert rows[-6] is False and rows[-4] is None and rows[-2:] == [False, None]
    assert rows[-3]["composer"]["lastHandoff"] == LAST and "pending" not in rows[-3]
    assert rows[-3]["canSend"] and not rows[-3]["canCancel"]
    print("Standalone delivered receipts, no run polling, no replay and display-only receipt passed.")



def offline_activation_cases(exe, env):
    """Exercise discovery and WinHTTP with a counting callback, never the shell."""
    def count(discovery, calls):
        with tempfile.TemporaryDirectory(dir=exe.parent) as directory:
            root = Path(directory)
            if discovery is not None:
                (root / "run").mkdir()
                (root / "run/assistant-v1.json").write_text(discovery, encoding="ascii")
            script = root / "calls.txt"
            script.write_bytes(("\n".join([*calls, "wake.count"]) + "\n").encode())
            result = subprocess.run(
                [str(exe), str(script), "-ansimalloc", "-unattended"], cwd=exe.parent,
                env=dict(env, CUEMESH_HOME=str(root)), creationflags=subprocess.CREATE_NO_WINDOW,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, check=True, timeout=15,
            )
            return int(result.stdout.splitlines()[-1])

    assert count(None, [dispatch(SEND), progress(), 'assistant.read\t{"extra":1}']) == 0
    assert count(None, ["stop", READ]) == 0
    assert count(None, ["pid", READ]) == 0
    assert count(None, [READ, READ, dispatch(SEND), READ]) == 1
    assert count(None, [READ]) == 1  # a new explicit open gets one fresh opportunity
    for invalid in ("{}", "bad", "x" * 4097,
                    wire({"version": 1, "endpoint": "http://localhost:12345/assistant/v1"})):
        assert count(invalid, [READ, "offline", READ]) == 0
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as absent:
        # Reserve an unused port without listening. Only this private loopback
        # address is contacted, and the session never receives an HTTP reply.
        absent.bind(("127.0.0.1", 0))
        port = absent.getsockname()[1]
        stale = wire({"version": 1, "endpoint": f"http://127.0.0.1:{port}/assistant/v1"})
        assert count(stale, [READ, READ]) == 1
    print("Missing and refused Desktop report once. Invalid descriptors, writes and cancellation never wake.")


def run(exe, env, no_listen=False):
    def case(steps, calls):
        transport = exercise_pipes if no_listen else exercise
        return transport(exe, env, steps, calls)

    boot = Step("bootstrap")
    initial = Step("getSnapshot", snapshot())
    opened = Step("open", snapshot("a"), {"sessionId": "a"})
    selected = Step("getSnapshot", snapshot("a"), {"sessionId": "a"})
    revoke = Step("revoke", {"state": "revoked"})
    if no_listen:
        # Exercise the actual session and first-read gate without a listening
        # socket, external process activation or a grant supplied by a user.
        rows = case([boot, initial, revoke], [
            "fixture.offline", dispatch(SEND), "wake.count", READ, READ, "wake.count",
            "fixture.online", READ, "wake.count", "close",
        ])
        assert rows[:7] == [None, False, 0, False, False, 1, None]
        assert rows[7]["connected"] and rows[8] == 1
        rows = case([boot, initial], [READ, "fixture.offline", READ, READ, "wake.count"])
        assert rows[0]["connected"] and rows[1:] == [None, False, False, 0]
        for status in (0, 401, 403, 409, 503):
            rows = case([Step("bootstrap", status=status)], [READ, "wake.count"])
            assert rows == [False, int(status == 0)], (status, rows)
        print("Offline first read, reconnect, refusal, denial, no write replay and user exit passed.")
        # No wall-clock sleeps: the previous publication still has its full
        # cooldown. The replacement, including one on the same port, does not.
        rows = case([Step("bootstrap", status=0), boot, initial, revoke],
                    [READ, READ, "fixture.replace", READ, "wake.count", "close"])
        assert rows[:3] == [False, False, None] and rows[3]["connected"] and rows[4] == 1
        rows = case([boot, initial, boot, initial, revoke],
                    [READ, "fixture.replace", dispatch(SEND), READ, "wake.count", "close"])
        assert rows[0]["connected"] and rows[2] is False and rows[3]["connected"] and rows[4] == 0
        rows = case([boot, initial, boot, initial, revoke], [READ, "fixture.replace", READ, "close"])
        assert rows[0]["connected"] and rows[2]["connected"] and rows[2]["sessionId"] is None
        slow = Step("bootstrap", elapsed_ms=59900, expected_timeout=60000)
        rows = case([slow, Step("getSnapshot", snapshot(), expected_timeout=2100), revoke],
                    [READ, "close"])
        assert rows[0]["connected"]
        rows = case([slow, Step("getSnapshot", status=401, elapsed_ms=2050, expected_timeout=2100),
                     Step("bootstrap", elapsed_ms=50, expected_timeout=50), revoke], [READ, "close"])
        assert rows == [False]  # no new snapshot request after the shared deadline
        print("Replacement bypasses stale cooldown. Shared read and reauthentication deadline passed.")
        handoff_cases(case, boot, initial, opened, selected, revoke)
        return

    offline_activation_cases(exe, env)
    for status in (401, 403, 409, 503):
        denied = Step("bootstrap", {"error": "denied"}, status=status)
        assert case([denied], [READ, "wake.count"]) == [False, 0]
    rows = case([boot, initial], [READ, "offline", READ, READ, "wake.count"])
    assert rows[0]["connected"] and rows[2:] == [False, False, 0]
    print("HTTP errors and explicit Desktop exit after a grant never wake the owner.")

    def send(context=None, **options):
        payload = {"sessionId": "a", "text": SEND["text"]}
        if context is not None:
            payload["context"] = context
        return Step("send", receipt("queued"), payload, **options)

    def active(status):
        return Step("getSnapshot", snapshot("a", status), {"sessionId": "a"})

    def events(after, seq, text):
        return Step("events", {"sessionId": "a", "after": seq, "events": [
            {"seq": seq - 1, "type": "prompt.delta", "data": {"runKey": "other", "delta": "internal-only"}},
            {"seq": seq, "type": "prompt.delta", "data": {"runKey": "run-1", "delta": text}},
        ]}, {"sessionId": "a", "after": after})

    def run_events(after, rows, cursor=None):
        data = {"sessionId": "a", "after": after if cursor is None else cursor,
                "events": rows}
        return Step("events", data, {"sessionId": "a", "after": after})

    done = snapshot("a", "completed")
    done["messages"].append({"id": "msg2", "role": "assistant", "content": "你好 🌏"})
    actions = [READ, dispatch(CREATE), READ, dispatch(OPEN), READ, dispatch({**SEND, "context": CONTEXT}),
               READ, READ, dispatch(CANCEL), READ, dispatch(CANCEL), READ, dispatch(SEND), READ,
               READ, "close", "close", READ]
    rows = case([boot, initial, Step("create", {"sessionId": "c"}, {"agentId": AGENT}),
                 Step("getSnapshot", {**snapshot("c"), "sessions": [
                     *snapshot()["sessions"], {"id": "c", "agent_id": AGENT, "updated_at": "now"}]},
                      {"sessionId": "c"}), opened, selected, send(CONTEXT), active("queued"),
                 events(-1, 2, "你"), active("running"), events(2, 4, "好 🌏"),
                 Step("cancel", receipt("cancel_requested"), {"sessionId": "a", "runKey": "run-1"}),
                 active("cancel_requested"), events(4, 6, "！"), active("cancelled"),
                 send(), Step("getSnapshot", done, {"sessionId": "a"}), active("failed"), revoke], actions)
    assert rows[0]["instanceId"] == INSTANCE and rows[0]["connected"] and rows[0]["canCreate"]
    assert not rows[0]["canSend"] and not rows[0]["canCancel"] and rows[0]["sessionId"] is None
    assert rows[0]["agent"] == {"id": AGENT, "name": "DCC Assistant"} and rows[0]["composer"] == COMPOSER
    assert rows[0]["sessions"][1]["title"] == "对话 B"
    assert all(rows[i] is None for i in (1, 3, 5, 8, 12))
    assert rows[2]["sessionId"] == "c" and rows[4]["sessionId"] == "a" and rows[4]["canSend"]
    assert rows[4]["sessions"][0]["title"] == "检查 🌏 level"
    assert rows[6]["pending"] == {"key": "run-1", "input": SEND["text"], "text": "你", "userMessageId": "msg1"}
    assert rows[7]["pending"]["text"] == "你好 🌏" and rows[7]["canCancel"] and not rows[7]["canSend"]
    assert rows[9]["pending"]["text"] == "你好 🌏！" and not rows[9]["canCancel"] and rows[10] is False
    assert "pending" not in rows[11] and rows[11]["canSend"]
    assert rows[13]["messages"][-1] == done["messages"][-1] and rows[14]["notice"]["kind"] == "error"
    assert rows[15] is False
    print("Read/create/open/send/cancel, typed view, UTF-8 attachments, events and terminal states passed.")

    for bad in ("missing", "pid", "uuid", "generation", "stop"):
        if bad in ("missing", "pid"):
            assert case([], [bad, READ]) == [False, False]
        after = case([boot, initial, revoke], [READ, bad, READ, "close", READ])
        assert after[1:] == [False] * 3
    assert case([], [dispatch(CREATE), "assistant.identity\t{}", "invoke\t{}", "assistant.read\t[]",
                     "assistant.read\t{\"pid\":1}", "assistant.read\t{}{}", "close", READ]) == [False] * 7

    invalid = [
        {"type": "bootstrap"}, {"type": "invoke", "command": "create"},
        {**OPEN, "sessionId": "foreign"}, {**OPEN, "sessionId": "A"},
        {**CREATE, "agentId": "DCC-ASSISTANT"}, {**SEND, "sessionId": "b"},
        {**SEND, "instanceId": INSTANCE}, {**SEND, "pid": 1}, {**SEND, "grant": "token"},
        {**SEND, "requestId": str(uuid.uuid4())}, {**SEND, "url": "http://127.0.0.1/"},
        {**SEND, "type": "SEND"}, {**SEND, "context": None}, {**SEND, "text": True},
        {**SEND, "text": "   "}, {**SEND, "text": "🌏" * 4097}, CANCEL,
        '{"type":"send","type":"send","sessionId":"a","text":"hello"}',
        '{"type":"send","seSSionId":"a","text":"hello"}',
        '{"type":"send","sessionId":"a","text":"bad\\u0000text"}',
        '{"type":"send","sessionId":"a","text":"bad\\ud800"}',
        '{"type":"send","sessionId":"a","text":"hello","context":}',
        '{"x":' + "[" * 30 + "]" * 30 + "}", "}", "{}", "[{}]", '{"x":"\\',
    ]
    image = CONTEXT["attachments"][1]
    text = CONTEXT["attachments"][0]
    contexts = [
        {**CONTEXT, "command": "exec"}, {**CONTEXT, "referenceSessionIds": ["a"]},
        {**CONTEXT, "referenceSessionIds": ["other"]}, {**CONTEXT, "referenceSessionIds": ["b"] * 9},
        {**CONTEXT, "skillIds": ["maya-scene"]}, {**CONTEXT, "skillIds": [LEVEL] * 2},
        {**CONTEXT, "attachments": [image] * 2}, {**CONTEXT, "attachments": [text] * 9},
        {**CONTEXT, "attachments": [{**text, "name": "x/file"}]},
        {**CONTEXT, "attachments": [{**text, "data": "界" * 1366}]},
        {**CONTEXT, "attachments": [{**image, "mimeType": "image/svg+xml"}]},
        {**CONTEXT, "attachments": [{**image, "data": "AQ==abcd"}]},
        {**CONTEXT, "attachments": [{**image, "url": "https://example.invalid"}]},
        {**CONTEXT, "attachments": [{**image, "data": base64.b64encode(bytes(1048577)).decode()}]},
    ]
    invalid.extend({**SEND, "context": c} for c in contexts)
    prefix = [READ, dispatch(OPEN), READ]
    connected = [boot, initial, opened, selected]
    rows = case([*connected, send(), revoke], [*prefix, *map(dispatch, invalid), dispatch(SEND), "close"])
    assert rows[3:-1] == [False] * len(invalid) and rows[-1] is None
    print("Local identity, generation, terminal close and strict intent/context checks passed.")

    # A new Desktop can accept larger turns than the native 4.18 transport.
    # Project the lower limits and reject forged requests before any POST.
    quotas = {"maxImages": 12, "maxAttachments": 12, "totalAttachmentBytes": 12 * 1024 * 1024}
    exact = len(text["data"].encode()) + len(base64.b64decode(image["data"]))
    for patch, expected in [
        ({}, (1, 8, 1048576 + 8 * 4096)),
        ({"maxImages": 0}, (0, 8, 1048576 + 8 * 4096)),
        ({"maxAttachments": 1}, (1, 1, 1048576 + 8 * 4096)),
        ({"totalAttachmentBytes": exact - 1}, (1, 8, exact - 1)),
        ({"maxImages": True, "maxAttachments": "8", "totalAttachmentBytes": -1}, (0, 0, 0)),
    ]:
        data = snapshot("a")
        data["composer"].update({**quotas, **patch})
        data["workbench"] = {"port": 9999}
        current = Step("getSnapshot", data, {"sessionId": "a"})
        context = CONTEXT if patch else {**CONTEXT, "attachments": [image, image]}
        rows = case([boot, initial, opened, current, revoke],
                    [*prefix, dispatch({**SEND, "context": context}), "close"])
        assert "workbench" not in rows[2]
        assert tuple(rows[2]["composer"][key] for key in quotas) == expected
        assert rows[3] is False
    data = snapshot("a")
    data["composer"].update({**quotas, "totalAttachmentBytes": exact})
    rows = case([boot, initial, opened, Step("getSnapshot", data, {"sessionId": "a"}), send(CONTEXT), revoke],
                [*prefix, dispatch({**SEND, "context": CONTEXT}), "close"])
    assert rows[3] is None
    print("Native attachment ceilings, exact combined UTF-8/image size and frame isolation passed.")

    boundary = {**CONTEXT, "attachments": [
        {**image, "data": base64.b64encode(bytes(1048576)).decode()},
        {**text, "data": "界" * 1365 + "\x01"},
    ]}
    rows = case([Step("bootstrap", mode="offset"), *connected[1:], send(boundary), revoke],
                [*prefix, dispatch({**SEND, "context": boundary}), "close"])
    assert rows[-1] is None
    empty_page = Step("events", {"sessionId": "a", "events": [], "after": 2},
                      {"sessionId": "a", "after": 2})
    repeat = events(2, 2, "duplicate")
    wrong_page = Step("events", {"sessionId": "b", "events": [], "after": 2},
                      {"sessionId": "a", "after": 2})
    stream = case([*connected, active("running"), events(-1, 2, "one"),
                   active("running"), repeat, active("retry_wait"), empty_page,
                   active("running"), wrong_page, revoke],
                  [*prefix, READ, READ, READ, READ, "close"])
    assert all(row["pending"]["text"] == "one" for row in stream[3:6]) and stream[-1] is False
    print("Exact byte limits, credential filtering and event cursor isolation passed.")

    def delta(seq, text, key="run-1", private=None):
        data = {"runKey": key, "delta": text}
        data.update(private or {})
        return {"seq": seq, "type": "prompt.delta", "data": data}

    terminal = {"seq": 3, "type": "prompt.completed",
                "data": {"runKey": "run-1", "status": "completed"}}

    def active_progress():
        return [active("running"), run_events(-1, [])]

    def progress_view(text=None, refresh=False):
        view = {"instanceId": INSTANCE, "sessionId": "a", "runKey": "run-1"}
        if text is not None:
            view["text"] = text
        if refresh:
            view["refresh"] = True
        return view

    progressed = case([boot, initial, opened, *active_progress(),
                       run_events(-1, [delta(1, "你", "other", {"args": "internal-only"}),
                                       delta(2, "你 🌏", "run-1", {"thinking": "internal-only"})], 2),
                       run_events(2, [delta(3, "，完成", "run-1")], 3),
                       run_events(3, []),
                       run_events(3, [terminal]),
                       Step("getSnapshot", {**snapshot("a", "completed"), "messages": [
                           *snapshot("a")["messages"],
                           {"id": "msg2", "role": "assistant", "content": "你好 🌏"}]},
                             {"sessionId": "a"}), revoke],
                      [READ, dispatch(OPEN), READ, progress(), progress(), progress(), progress(),
                       READ, "close"])
    assert progressed[3] == progress_view("你 🌏")
    assert progressed[4] == progress_view("你 🌏，完成")
    assert progressed[5] == progress_view()
    assert progressed[6] == progress_view(refresh=True)
    assert progressed[7]["messages"][-1] == {"id": "msg2", "role": "assistant", "content": "你好 🌏"}

    for bad in (progress(sessionId="b"), progress(runKey="run-2"), progress(extra=1),
                progress(sessionId="A"), progress(runKey="RUN-1"),
                "assistant.progress\t" + '{"type":"progress","sessionId":"a","runKey":"run-1","runKey":"run-1"}'):
        assert case([boot, initial, opened, *active_progress(), selected, revoke],
                    [*prefix, READ, bad, "close"])[-1] is False
    assert case([boot, initial, opened, revoke],
                [READ, dispatch(OPEN), progress(), "close"])[-1] is False
    assert case([], [progress(), "close"]) == [False]
    def progress_invalid(rows):
        views = case([boot, initial, opened, *active_progress(), run_events(-1, rows, 2), revoke],
                     [READ, dispatch(OPEN), READ, progress(), "close"])
        assert views[-1] == progress_view(refresh=True), views

    progress_invalid([delta(2, "no-key", "")])
    assert case([boot, initial, opened, *active_progress(), revoke],
                [READ, dispatch(OPEN), READ, progress(sessionId="b"), "close"])[-1] is False
    print("Cumulative progress, terminal refresh, single-flight fallback and strict progress scope passed.")

    read_auth = case([boot, initial, opened, Step("getSnapshot", payload={"sessionId": "a"}, status=401),
                      boot, initial, revoke], [*prefix, "close"])
    assert read_auth[2]["sessionId"] is None and not read_auth[2]["canSend"]
    write_auth = case([*connected, send(status=401), boot, initial, revoke],
                      [*prefix, dispatch(SEND), dispatch(SEND), READ, "close"])
    assert write_auth[3:5] == [False, False] and write_auth[5]["sessionId"] is None
    again = case([boot, Step("getSnapshot", status=401), boot, Step("getSnapshot", status=401)],
                 [READ, "close"])
    assert again == [False]
    rejected = case([*connected, send(status=307), revoke], [*prefix, dispatch(SEND), "close"])
    assert rejected[-1] is False
    conflict = case([*connected, send(status=409, mode="conflict"), selected, revoke],
                    [*prefix, dispatch(SEND), READ, "close"])
    assert conflict[-2] is False and conflict[-1]["sessionId"] == "a"
    lost = case([*connected, send(status=409, mode="instance_unavailable"), revoke],
                [*prefix, dispatch(SEND), READ, "close"])
    assert lost[-2:] == [False, False]
    assert case([Step("bootstrap", mode="rotate")], [READ, "close"]) == [False]
    assert case([boot, Step("getSnapshot", snapshot(), mode="rotate")],
                [READ, dispatch(CREATE), "close"]) == [False, False]
    assert case([boot, Step("getSnapshot", mode="interrupt"), revoke],
                ["interrupt", READ, "close"]) == [False, False]
    assert case([boot, initial, Step("revoke", mode="stall")], [READ, "close"])[0]["connected"]
    print("Read-only reauthentication, no write replay, descriptor replacement, cancellation and bounded revoke passed.")

    for invalid in ({"grant": "x" * 64, "expiresAt": "2099-01-01T00:00:00Z"},
                    {"grant": "a" * 64 + "\r\nextra", "expiresAt": "2099-01-01T00:00:00Z"},
                    {"grant": "a" * 64, "expiresAt": "2001-01-01T00:00:00Z"},
                    b'{"version":1,"ok":true,"data":{},"data":{}}', b'{"version":1,"ok":"true"}',
                    b'{"version":1,"ok":true,"data":{"grant":"\xff"}}'):
        assert case([Step("bootstrap", invalid)], [READ, "close"]) == [False]
    for response in (Step("getSnapshot", mode="echo"), Step("getSnapshot", snapshot(), mode="truncated"),
                     Step("getSnapshot", snapshot(), mode="type"),
                     Step("getSnapshot", b"x" * (4 * 1024 * 1024 + 1)),
                     Step("getSnapshot", b"x" * (4 * 1024 * 1024 + 1), mode="no-length"),
                     Step("getSnapshot", {**snapshot(), "sessionId": "foreign"}),
                     Step("getSnapshot", {**snapshot(), "agent": {"id": "foreign"}})):
        assert case([boot, response, revoke], [READ, "close"]) == [False]
    print("Invalid grants, wrong scopes, malformed, truncated and oversized responses rejected.")
    handoff_cases(case, boot, initial, opened, selected, revoke)
    def workspace_case(steps, calls, send_step=None):
        wire_steps = []
        for step in steps:
            if step.operation in ("chooseWorkspace", "clearWorkspace"):
                payload = {"sessionId": "a"}
                if step.operation == "clearWorkspace":
                    payload["workspaceId"] = WORKSPACE_SELECTED["selected"]["id"]
            elif send_step is not None and step is send_step:
                payload = {"sessionId": "a", "text": SEND["text"], "context": workspace_context}
            else:
                wire_steps.append(step)
                continue
            wire_steps.append(Step(step.operation, step.data, payload))
        return case(wire_steps, calls)

    def row_workspace(rows):
        return [row.get("workspace") if isinstance(row, dict) else None for row in rows]

    ws_boot = Step("bootstrap")
    ws_initial = Step("getSnapshot", workspace_snapshot())
    ws_open = Step("open", workspace_snapshot("a", workspace=WORKSPACE_SELECTED), {"sessionId": "a"})
    ws_read = Step("getSnapshot", workspace_snapshot("a", workspace=WORKSPACE_SELECTED), {"sessionId": "a"})
    ws_revoke = Step("revoke", {"state": "revoked"})
    ws_start = [ws_boot, ws_initial, ws_open, ws_read]
    ws_prefix = [READ, dispatch(OPEN), READ]
    rows = workspace_case([*ws_start, Step("chooseWorkspace", {}), ws_revoke],
                          [*ws_prefix, "assistant.workspace\t" + wire({"type": "chooseWorkspace",
                                                                          "sessionId": "a"}), "close"])
    assert row_workspace(rows)[2:] == [WORKSPACE_SELECTED, None]
    rows = workspace_case([*ws_start, Step("clearWorkspace", {},
                                           {"sessionId": "a", "workspaceId": WORKSPACE_SELECTED["selected"]["id"]}),
                           ws_revoke],
                          [*ws_prefix, "assistant.workspace\t" + wire({"type": "clearWorkspace",
                                                                          "sessionId": "a",
                                                                          "workspaceId": WORKSPACE_SELECTED["selected"]["id"]}),
                           "close"])
    assert row_workspace(rows)[2].get("selected") == WORKSPACE_SELECTED["selected"]

    workspace_context = {**EMPTY_CONTEXT, "workspaceId": WORKSPACE_SELECTED["selected"]["id"]}
    ws_send_context = Step("send", receipt("queued"),
                           {"sessionId": "a", "text": SEND["text"], "context": workspace_context,
                            "mode": "coding"})
    ws_send_call = dispatch({**SEND, "context": workspace_context, "mode": "coding"})
    rows = workspace_case([*ws_start, ws_send_context, ws_revoke],
                          [*ws_prefix, ws_send_call, "close"], send_step=ws_send_context)
    assert rows[3] is None

    bad_workspaces = [
        {"supported": False},
        {"supported": True, "selected": {"id": "ABC", "label": "x"}},
        {"supported": True, "selected": {"id": WORKSPACE_SELECTED["selected"]["id"], "label": "../x"}},
        {"supported": True, "selected": {"id": WORKSPACE_SELECTED["selected"]["id"], "label": "x/y"}},
        {"supported": True, "selected": {"id": WORKSPACE_SELECTED["selected"]["id"], "label": "x" * 97}},
    ]
    for bad in bad_workspaces:
        rows = workspace_case([ws_boot, Step("getSnapshot", workspace_snapshot(workspace=bad)), ws_revoke],
                              [READ, "close"])
        assert (rows[0] is False or rows[0].get("workspace") is None)

    for context in ({**EMPTY_CONTEXT, "workspaceId": "BAD"},
                    {**EMPTY_CONTEXT, "workspaceId": WORKSPACE_SELECTED["selected"]["id"],
                     "handoffTargetId": TARGET},
                    {**EMPTY_CONTEXT, "workspaceId": WORKSPACE_SELECTED["selected"]["id"],
                     "inspection": {"nodeName": "Node", "attribute": "x"}},
                    {**EMPTY_CONTEXT, "workspaceId": WORKSPACE_SELECTED["selected"]["id"],
                     "inspection": {"nodeName": "../Node"}},
                    {**EMPTY_CONTEXT, "workspaceId": WORKSPACE_SELECTED["selected"]["id"],
                     "inspection": {"attribute": "x.y"}}):
        rows = workspace_case([*ws_start, revoke],
                              [*ws_prefix, dispatch({**SEND, "context": context, "mode": "coding"}), "close"])
        assert rows[-1] is False

    for illegal in [
        "assistant.workspace\t" + wire({"type": "chooseWorkspace", "sessionId": "a", "workspaceId": "x"}),
        "assistant.workspace\t" + wire({"type": "chooseWorkspace", "sessionId": "a", "path": "C:/"}),
        dispatch({"type": "chooseWorkspace", "sessionId": "a"}),
        dispatch({**SEND, "context": workspace_context}),
    ]:
        rows = case([*ws_start, ws_revoke], [*ws_prefix, illegal, "close"])
        assert rows[-1] is False

    # The very first choice has a capability, but no selected ID yet.
    empty_selection = Step("getSnapshot", workspace_snapshot("a", workspace={"supported": True}),
                           {"sessionId": "a"})
    rows = workspace_case([ws_boot, ws_initial, ws_open, empty_selection, Step("chooseWorkspace", {}), ws_revoke],
                          [*ws_prefix, "assistant.workspace\t" + wire({"type": "chooseWorkspace",
                                                                      "sessionId": "a"}), "close"])
    assert rows[2]["workspace"] == {"supported": True} and rows[-1] is None

    rows = workspace_case([ws_boot, Step("getSnapshot", workspace_snapshot()), ws_revoke],
                          [READ, "assistant.workspace\t" + wire({"type": "chooseWorkspace", "sessionId": "a"}), "close"])
    assert rows[-1] is False
    print("Workspace picker, strict context, attempt fields and inspection boundaries passed.")

    # Typed, inert dictation exchange. The test never starts a recognizer.
    voice = {"supported": True, "languages": ["zh-CN"]}
    preferences = {
        "version": 1, "theme": "dark", "chatFont": "codex-sans",
        "reasoningDisplayMode": "steps_only", "dictationLocale": "zh-CN",
    }
    voice_snapshot = {
        **workspace_snapshot("a"),
        "dictation": voice,
        "preferences": {**preferences, "private": "not-a-public-setting"},
    }
    voice_read = Step("getSnapshot", voice_snapshot, {"sessionId": "a"})
    recording = "853dd317-5d9e-46a0-804c-8f2c5626f4ce"
    def voice_operation(action, state, lang=None, text=""):
        payload = {"action": action, "recordingId": recording, "sessionId": "a"}
        if lang:
            payload["language"] = lang
        response = {"recordingId": recording, "state": state, "text": text, "partial": ""}
        command = "assistant.dictation\t" + wire({"type": "dictation", **payload})
        return Step("dictation", response, payload), command
    voice_ops = [voice_operation("start", "starting", "zh-CN"), voice_operation("read", "listening"),
                 voice_operation("finish", "finishing"), voice_operation("read", "ended", text="检查网格")]
    steps = [ws_boot, ws_initial, ws_open, voice_read]
    rows = case([*steps, *(op for op, _ in voice_ops), ws_revoke],
                [*ws_prefix, *(cmd for _, cmd in voice_ops), "close"])
    assert rows[2]["dictation"] == voice and rows[-1]["text"] == "检查网格"
    assert rows[2]["preferences"] == preferences
    for cmd in [voice_operation("start", "starting", "en-US")[1],
                voice_operation("read", "listening")[1],
                voice_ops[0][1].replace("assistant.dictation", "assistant.dispatch"),
                voice_ops[0][1].replace(recording, "not-a-session")]:
        assert case([*steps, ws_revoke], [*ws_prefix, cmd, "close"])[-1] is False
    print("Scoped local dictation, language, method and session checks passed.")



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine-root", required=True, type=Path)
    parser.add_argument("--no-listen", action="store_true",
                        help="Run handoff contracts through pipes only, without WinHTTP or TCP.")
    args = parser.parse_args()
    engine = args.engine_root.resolve() / "Engine"
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        driver = compile_driver(engine, root, args.no_listen)
        home = str(root / "isolated profile")
        env = dict(os.environ, CUEMESH_HOME=home, USERPROFILE=home,
                   PATH=str(engine / "Binaries/Win64") + os.pathsep + os.environ["PATH"])
        run(driver, env, args.no_listen)


if __name__ == "__main__":
    main()
