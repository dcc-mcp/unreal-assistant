"""Headless Win64 session tests. Run from an x64 MSVC developer shell with
python -B tests/ue418/session_test.py --engine-root <UE_4.18>
Only the Core and Json libraries are used. No editor startup, staging or browser.
"""

import argparse
import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
import uuid

HERE = Path(__file__).resolve().parent
PRIVATE = HERE.parents[1] / "legacy/ue418/Source/AuroraViewAssistant418/Private"
INSTANCE = "00ab00cd-0001-4234-8abc-0123456789ef"
AGENT = "dcc-assistant"
LEVEL = "unreal-level"
READ = "assistant.read\t{}"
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


def compile_driver(engine, directory):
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
    subprocess.run(["cl.exe", "/nologo", "/std:c++14", "/W4", "/bigobj", "/MD", "/GR-",
                    "/D_HAS_EXCEPTIONS=0", *("/I" + str(path) for path in includes),
                    *("/D" + value for value in defines), str(PRIVATE / "AssistantSession.cpp"),
                    str(HERE / "session_driver.cpp"), "winhttp.lib", str(libs / "UE4Editor-Core.lib"),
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


@dataclass
class Step:
    operation: str
    data: object = None
    payload: object = None
    status: int = 200
    mode: str = ""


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
        data = step.data
        if step.operation == "bootstrap" and data is None:
            token = secrets.token_hex(32)
            server.tokens[index] = token
            expires = datetime.now(timezone.utc) + timedelta(minutes=30)
            if step.mode == "offset":
                expires = expires.astimezone(timezone(timedelta(hours=8)))
            data = {"grant": token, "expiresAt": expires.isoformat(timespec="microseconds")}
        if step.mode == "echo":
            data = {**snapshot(), "agent": {"id": AGENT, "name": next(iter(server.tokens.values()))}}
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
        body = data if isinstance(data, bytes) else wire({"version": 1, "ok": True, "data": data}).encode()
        if step.status != 200:
            body = wire({"version": 1, "ok": False,
                         "error": {"code": step.mode or "unauthorized", "message": "internal-only"}}).encode()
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
    for index, (step, (method, path, headers, raw)) in enumerate(zip(server.steps, server.requests)):
        assert (method, path) == ("POST", "/assistant/v1")
        assert headers["Host"] == f"127.0.0.1:{server.server_port}"
        assert headers["Content-Type"] == "application/json"
        assert not any(name in headers for name in ("Origin", "Referer", "Cookie", "Proxy-Authorization"))
        if step.operation == "bootstrap":
            assert "Authorization" not in headers
            token = server.tokens.get(index)
        else:
            assert token and headers.get_all("Authorization") == ["Bearer " + token]
        assert len(raw) <= 2 * 1024 * 1024
        assert all(value.encode() not in raw for value in server.tokens.values())
        body = json.loads(raw.decode("utf-8"))
        if step.operation == "send":
            key = body["payload"].pop("requestId")
            assert uuid.UUID(key).version == 4 and str(uuid.UUID(key)) == key and key not in request_ids
            request_ids.add(key)
        assert body == {"version": 1, "operation": step.operation, "payload": step.payload or {},
                        "instance": {"dccType": "unreal", "pid": server.child.pid, "instanceId": INSTANCE}}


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
        raw = output.read()
        assert b"internal-only" not in raw and all(t.encode() not in raw for t in server.tokens.values())
        rows = []
        for index, line in enumerate(raw.splitlines()):
            try:
                rows.append(False if line == b"-" else json.loads(line))
            except ValueError as exc:
                raise AssertionError(f"Malformed view {index}, {len(line)} bytes of {len(raw)} total") from exc
        assert len(rows) == len(calls) - calls.count("close")
        return rows


def run(exe, env):
    def case(steps, calls):
        return exercise(exe, env, steps, calls)

    boot = Step("bootstrap")
    initial = Step("getSnapshot", snapshot())
    opened = Step("open", snapshot("a"), {"sessionId": "a"})
    selected = Step("getSnapshot", snapshot("a"), {"sessionId": "a"})
    revoke = Step("revoke", {"state": "revoked"})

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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine-root", required=True, type=Path)
    engine = parser.parse_args().engine_root.resolve() / "Engine"
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        driver = compile_driver(engine, root)
        home = str(root / "isolated profile")
        env = dict(os.environ, CUEMESH_HOME=home, USERPROFILE=home,
                   PATH=str(engine / "Binaries/Win64") + os.pathsep + os.environ["PATH"])
        run(driver, env)


if __name__ == "__main__":
    main()
