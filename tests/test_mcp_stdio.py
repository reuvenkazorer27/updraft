"""End to end: spawn the real server, speak MCP over stdio, approve through
the panel's HTTP API the way the page does."""
import http.client
import json
import queue
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

import pytest


class Server:
    def __init__(self):
        self.p = subprocess.Popen(
            [sys.executable, "-m", "updraft", "serve", "--mock", "--no-companion"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.url = None
        self.lines: queue.Queue = queue.Queue()
        t0 = time.time()
        while time.time() - t0 < 20:
            line = self.p.stderr.readline().decode("utf-8", "replace")
            if "approval panel:" in line:
                self.url = line.split("approval panel:")[1].strip()
                break
        assert self.url, "no panel url on stderr"
        threading.Thread(target=self._drain_err, daemon=True).start()
        threading.Thread(target=self._read, daemon=True).start()
        self.n = 0

    def _drain_err(self):
        for _ in self.p.stderr:
            pass

    def _read(self):
        for raw in self.p.stdout:
            self.lines.put(json.loads(raw))

    def send(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            self.n += 1
            msg["id"] = self.n
        self.p.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
        self.p.stdin.flush()
        if notify:
            return None
        while True:
            m = self.lines.get(timeout=30)
            if m.get("id") == self.n:
                return m

    def call(self, name, args=None):
        return self.send("tools/call", {"name": name, "arguments": args or {}})["result"]

    def http(self, method, path, body=None, headers=None):
        u = urlsplit(self.url)
        c = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
        h = {"host": f"127.0.0.1:{u.port}"}
        h.update(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h.setdefault("content-type", "application/json")
        c.request(method, u.path.rstrip("/") + path, body=data, headers=h)
        r = c.getresponse()
        return r.status, r.read()

    def close(self):
        self.p.kill()


@pytest.fixture
def srv():
    s = Server()
    s.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                          "clientInfo": {"name": "test", "version": "0"}})
    s.send("notifications/initialized", notify=True)
    yield s
    s.close()


def text_of(res):
    return "\n".join(c.get("text", "") for c in res["content"] if c["type"] == "text")


def test_tools_listed(srv):
    tools = {t["name"] for t in srv.send("tools/list")["result"]["tools"]}
    assert {"capture_screen", "list_elements", "preview_actions", "execute_actions",
            "show_on_screen", "zoom", "list_windows", "user_input", "screen_info"} <= tools


def test_preview_then_panel_approval_then_execute(srv):
    cap = srv.call("capture_screen")
    assert any(c["type"] == "image" for c in cap["content"])
    srv.call("list_elements")
    pv = srv.call("preview_actions", {"actions": [{"type": "click", "element": "e1"}],
                                      "comment": "פותח פתק חדש"})
    assert "PREVIEW ONLY" in text_of(pv)
    key = text_of(pv).split("preview_key: ")[1].split()[0]

    st, body = srv.http("GET", "/api/state")
    state = json.loads(body)
    assert st == 200 and state["pending"]["key"] == key
    assert srv.http("GET", "/api/preview")[0] == 200

    def approve():
        time.sleep(0.4)
        srv.http("POST", "/api/approve", {"confirm": False})
    threading.Thread(target=approve, daemon=True).start()
    ex = srv.call("execute_actions", {"preview_key": key, "wait_seconds": 10})
    assert "executed 1" in text_of(ex), text_of(ex)
    assert any(c["type"] == "image" for c in ex["content"])


def test_execute_without_approval_waits_and_runs_nothing(srv):
    srv.call("capture_screen")
    pv = srv.call("preview_actions", {"actions": [{"type": "click", "x": 10, "y": 10}]})
    key = text_of(pv).split("preview_key: ")[1].split()[0]
    ex = srv.call("execute_actions", {"preview_key": key, "wait_seconds": 1})
    assert "nothing ran" in text_of(ex)


def test_panel_rejects_forgeries(srv):
    u = urlsplit(srv.url)
    bad = srv.url.replace(u.path.split("/")[2], "wrong-token")
    c = http.client.HTTPConnection(u.hostname, u.port, timeout=5)
    c.request("GET", urlsplit(bad).path, headers={"host": f"127.0.0.1:{u.port}"})
    assert c.getresponse().status == 403
    assert srv.http("GET", "/api/state", headers={"host": "evil.example:80"})[0] == 403
    assert srv.http("POST", "/api/approve", {"confirm": True}, {"origin": "http://evil.example"})[0] == 403
    # a plain HTML form post (no JSON) cannot approve
    assert srv.http("POST", "/api/approve", None, {"content-type": "application/x-www-form-urlencoded"})[0] == 415


def test_goal_from_panel_reaches_model(srv):
    assert srv.http("POST", "/api/note", {"kind": "goal", "text": "תפתח לי את המחשבון"})[0] == 200
    out = text_of(srv.call("user_input"))
    assert "תפתח לי את המחשבון" in out


def test_errors_are_tool_errors_not_crashes(srv):
    res = srv.call("preview_actions", {"actions": [{"type": "click", "x": 1, "y": 1}]})
    assert res.get("isError") or res.get("is_error")
    assert "capture_screen" in text_of(res)
