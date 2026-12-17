"""The local approval panel: loopback only, random token in the path, Host
and Origin checked, JSON-only POSTs. The page long-polls /api/state, so it
updates live without reloading (the prototype reloaded every 3 s, wiping
whatever you were typing)."""
from __future__ import annotations

import hmac
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import urlsplit, parse_qs

from .gate import Gate, GateError
from .hub import Hub


class Panel:
    def __init__(self, gate: Gate, hub: Hub, port: int = 0) -> None:
        self.gate, self.hub = gate, hub
        self.token = secrets.token_urlsafe(24)
        panel = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "updraft"
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):  # keep stderr clean for MCP hosts
                pass

            def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8") -> None:
                self.send_response(code)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(body)))
                self.send_header("cache-control", "no-store")
                self.send_header("x-frame-options", "DENY")
                self.send_header("referrer-policy", "no-referrer")
                self.send_header("content-security-policy",
                                 "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; font-src 'self' data:; "
                                 "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; "
                                 "frame-ancestors 'none'")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, code: int, obj) -> None:
                self._send(code, json.dumps(obj, ensure_ascii=False).encode())

            def _route(self) -> str | None:
                host = (self.headers.get("host") or "").lower()
                port = self.server.server_address[1]
                if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                    self._send(403, b"forbidden", "text/plain")
                    return None
                path = urlsplit(self.path).path
                prefix = "/t/"
                if not path.startswith(prefix):
                    self._send(404, b"not found", "text/plain")
                    return None
                tok, _, rest = path[len(prefix):].partition("/")
                if not hmac.compare_digest(tok, panel.token):
                    self._send(403, b"forbidden", "text/plain")
                    return None
                return "/" + rest

            def do_GET(self):
                r = self._route()
                if r is None:
                    return
                q = parse_qs(urlsplit(self.path).query)
                pages = {"/": "panel.html", "/companion": "companion.html", "/ear": "ear.html"}
                if r.rstrip("/") in pages or r == "/":
                    name = pages[r.rstrip("/") or "/"]
                    html = resources.files("updraft").joinpath("web", name).read_text(encoding="utf-8")
                    self._send(200, html.encode(), "text/html; charset=utf-8")
                elif r.startswith("/assets/"):
                    name = r[len("/assets/"):]
                    if not name or "/" in name or "\\" in name or name.startswith("."):
                        self._send(404, b"", "text/plain")
                        return
                    f = resources.files("updraft").joinpath("web", "assets", name)
                    if not f.is_file():
                        self._send(404, b"", "text/plain")
                        return
                    ext = name.rsplit(".", 1)[-1].lower()
                    ctype = {"woff2": "font/woff2", "woff": "font/woff", "ttf": "font/ttf", "svg": "image/svg+xml",
                             "png": "image/png", "webp": "image/webp", "jpg": "image/jpeg", "css": "text/css",
                             "js": "text/javascript", "mp4": "video/mp4", "webm": "video/webm"}.get(ext, "application/octet-stream")
                    self._send(200, f.read_bytes(), ctype)
                elif r == "/api/state":
                    since = int(q.get("since", ["-1"])[0] or -1)
                    if since == panel.hub.version:
                        panel.hub.wait_change(since, 20.0)
                    self._json(200, panel.state())
                elif r == "/api/preview":
                    p = panel.hub.pending
                    if not p:
                        self._send(404, b"", "text/plain")
                    else:
                        self._send(200, p.image, f"image/{p.image_fmt}")
                elif r == "/api/last":
                    li = panel.hub.last_image
                    if not li:
                        self._send(404, b"", "text/plain")
                    else:
                        self._send(200, li[0], f"image/{li[1]}")
                else:
                    self._send(404, b"not found", "text/plain")

            def do_POST(self):
                r = self._route()
                if r is None:
                    return
                origin = self.headers.get("origin")
                port = self.server.server_address[1]
                if origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                    self._send(403, b"bad origin", "text/plain")
                    return
                if not (self.headers.get("content-type") or "").startswith("application/json"):
                    self._send(415, b"json only", "text/plain")
                    return
                n = min(int(self.headers.get("content-length") or 0), 16_384)
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    body = {}
                try:
                    if r == "/api/approve":
                        key = panel.gate.authorize(confirm_irreversible=bool(body.get("confirm")))
                        panel.hub.event("approve", "✓ אושר בפאנל / approved in panel", key=key)
                    elif r == "/api/cancel":
                        panel.gate.deny()
                        panel.hub.event("cancel", "בוטל בפאנל / cancelled in panel")
                    elif r == "/api/stop":
                        panel.gate.stop()
                        panel.hub.event("stop", "■ עצירה / STOP pressed")
                        panel.hub.set_status("■ נעצר - נדרש אישור חדש / STOPPED", working=False)
                    elif r == "/api/say":
                        text = str(body.get("text", "")).strip()[:6000]
                        if text:
                            panel.gate.resume()  # a new instruction from the user lifts an earlier STOP
                            if panel.gate.pending is not None:
                                # A step was waiting for approval and the brain is blocked on it, so the new
                                # words would sit unheard. Saying something new means "not that": cancel it.
                                panel.gate.deny()
                                panel.hub.pending = None
                                panel.hub.event("policy", "בוטל כי ביקשת משהו חדש / cancelled: you asked for something new")
                            if panel.hub.on_utterance:
                                panel.hub.on_utterance(text)
                            else:
                                panel.hub.add_note("goal", text)
                    elif r == "/api/interrupt":
                        panel.gate.stop()
                        panel.gate.deny()
                        if panel.hub.on_interrupt:
                            panel.hub.on_interrupt()
                        panel.hub.event("stop", "■ עצירה / STOP pressed")
                        panel.hub.set_status("■ נעצר / STOPPED", working=False)
                    elif r == "/api/hold":
                        panel.hub.hold_to_talk = bool(body.get("on"))
                        panel.hub.bump()
                    elif r == "/api/voice":
                        panel.hub.voice = bool(body.get("on"))
                    elif r == "/api/voices":
                        if body.get("names"):
                            panel.hub.voices = [str(n)[:80] for n in body["names"]][:200]
                            he = [n for n in panel.hub.voices if "[he" in n]
                            panel.hub.event("voices", f"Hebrew: {'; '.join(he) or 'none'} | {len(panel.hub.voices) - len(he)} English")
                        if body.get("used"):
                            panel.hub.event("voice", f"{str(body['used'])[:80]} ({body.get('gender')})")
                    elif r == "/api/speaking":
                        panel.hub.speaking = bool(body.get("on"))
                    elif r == "/api/autopilot":
                        panel.gate.autopilot = bool(body.get("on"))
                        panel.hub.event("policy", "טייס אוטומטי פועל / autopilot on" if panel.gate.autopilot
                                        else "כל צעד באישור / approve every step")
                    elif r == "/api/window":
                        if panel.hub.on_window:
                            kind = str(body.get("kind", ""))
                            if kind in ("height", "keyboard"):
                                panel.hub.on_window(kind, body.get("value"))
                    elif r == "/api/listen":
                        panel.hub.listening = bool(body.get("on"))
                        if not panel.hub.listening:
                            panel.hub.heard = ""
                        panel.hub.bump()
                    elif r == "/api/heard":
                        from .lexicon import normalize
                        panel.hub.heard = normalize(str(body.get("text", "")))[-2000:]
                        panel.hub.bump()
                    elif r == "/api/level":
                        try:
                            panel.hub.level = max(0.0, min(1.0, float(body.get("v", 0))))
                        except (TypeError, ValueError):
                            pass
                        self._json(200, {"ok": True})
                        return
                    elif r == "/api/lang":
                        panel.hub.lang = "en" if body.get("lang") == "en" else "he"
                        panel.hub.bump()
                    elif r == "/api/clear":
                        panel.hub.says.clear()
                        panel.hub.bump()
                    elif r == "/api/note":
                        kind = "goal" if body.get("kind") == "goal" else "steer"
                        panel.hub.add_note(kind, str(body.get("text", "")))
                    else:
                        self._send(404, b"not found", "text/plain")
                        return
                    self._json(200, {"ok": True})
                except GateError as e:
                    self._json(409, {"ok": False, "error": str(e)})

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):  # browser closed a long-poll: not an error
                pass

            def server_bind(self):
                # skip HTTPServer's socket.getfqdn(): on macOS that name lookup asks to "find devices on local networks"
                import socketserver
                socketserver.TCPServer.server_bind(self)
                self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

        self.httpd = Server(("127.0.0.1", port), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/t/{self.token}/"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True, name="updraft-panel")

    def start(self) -> "Panel":
        self.thread.start()
        return self

    def state(self) -> dict:
        h, g = self.hub, self.gate
        p = h.pending
        return {
            "v": h.version,
            "mode": h.mode,
            "status": h.status,
            "working": h.working,
            "stopped": g.stopped and not p,  # a new batch waiting for approval outranks an old STOP
            "pending": None if not p else {
                "key": p.key, "actions": p.actions, "irreversible": p.irreversible,
                "comment": p.comment, "target": p.target, "age": round(time.time() - p.created, 1),
            },
            "auth_left": g.auth_remaining(),
            "ttl": g.ttl,
            "events": list(h.events)[-40:],
            "queued": len(h.goals) + len(h.steer),
            "has_last": h.last_image is not None,
            "autopilot": g.autopilot,
            "says": list(h.says),
            "caption": h.caption,
            "brain": h.brain,
            "mic_toggle": h.mic_toggle,
            "live": h.on_utterance is not None,
            "lang": h.lang,
            "voice": h.voice,
            "voice_gender": h.voice_gender,
            "hold": h.hold_to_talk,
            "brain_kind": h.brain_kind,
            "speaking": h.speaking,
            "listening": h.listening,
            "heard": h.heard,
        }
