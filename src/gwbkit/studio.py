"""The studio: a small web app, on this computer only, for designing screens by typing, dropping in a picture or dragging."""

from __future__ import annotations

import base64
import binascii
import hmac
import io
import json
import re
import secrets
import subprocess
import threading
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlsplit

from . import ai, pages, screens
from .loader import LoadError
from .symbols import SYMBOLS, guess
from .workspace import Workspace

MAX_BODY = 60 * 1024 * 1024
POLICY = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; connect-src 'self'; "
          "frame-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")


class App:
    def __init__(self, ws: Workspace):
        self.ws = ws
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.RLock()
        self.busy = threading.Lock()
        self.session = ""
        self.proc: Optional[subprocess.Popen] = None

    def state(self) -> dict:
        _, index = self.ws.tags()
        listing = []
        for n in self.ws.names():
            try:
                spec = self.ws.read(n)
                issues, _ = self.ws.check(spec)
                bad = next((i for i in issues if i["level"] == "error"), None)
                listing.append({"name": n, "title": spec.get("title", n) if isinstance(spec, dict) else n,
                                "error": f"{bad['where']}: {bad['message']}" if bad else ""})
            except LoadError as e:
                listing.append({"name": n, "title": n, "error": str(e)})
        return {"name": self.ws.name, "theme": self.ws.theme, "screens": listing, "claude": bool(ai.available(self.ws)), "aiOff": ai.off(self.ws),
                "areas": self.ws.areas(),
                "hasTags": index.known, "kinds": {k: s.about for k, s in SYMBOLS.items()},
                "equipment": [{"path": i.full, "name": i.name, "udt": i.type_path, "kind": guess(i.name, i.type_path)}
                              for i in index.items.values()]}

    def screen(self, name: str) -> dict:
        spec = self.ws.read(name)
        issues, layout = self.ws.check(spec)
        return {"spec": spec, "issues": issues, "layout": layout}

    def save(self, body: dict) -> dict:
        name, issues, layout = self.ws.save(body.get("spec"), str(body.get("replaces") or ""))
        return {"name": name, "issues": issues, "layout": layout}

    def start(self, title: str, area: str) -> dict:
        if title and self.ws.file(title).exists():
            raise LoadError("There's already a screen with that name")
        return self.save({"spec": self.ws.starter(title, area)})

    def preview(self, name: str) -> str:
        if not name:
            return pages.preview(self.ws.project()[0])
        _, index = self.ws.tags()
        pr = pages.empty(self.ws.name, self.ws.theme)
        url, issues, _ = screens.compile_screen(self.ws.read(name), index, pr, self.ws._titles())
        if url is None:
            raise LoadError("; ".join(i.message for i in issues if i.level == "error"))
        pr.pages["/"] = pr.pages[url]
        return pages.preview(pr)

    def export(self) -> bytes:
        pr, _ = self.ws.project()
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for name, text in pages.files(pr).items():
                z.writestr(name, text)
        return out.getvalue()

    def chat(self, body: dict):
        """Events for one request, one at a time."""
        prompt = str(body.get("prompt") or "").strip()
        files = body.get("pictures") or []
        if not prompt and not files:
            raise LoadError("say what you want first")
        if not self.busy.acquire(blocking=False):
            raise LoadError("Claude is still working on the last request")
        try:
            names = []
            for f in files[:5]:
                try:
                    data = base64.b64decode(str(f.get("data", "")), validate=True)
                except (binascii.Error, AttributeError) as e:
                    raise LoadError("that picture didn't upload properly") from e
                names.append(ai.add_picture(self.ws, name=str(f.get("name", "picture.png")), data=data))
            text = prompt or "Build a screen from this picture."
            if names:
                text += "\n\nWork from " + " and ".join(f"pictures/{n}" for n in names) + ". Read it before anything else."
            if body.get("screen"):
                text += f"\n\n(The screen open right now is \"{body['screen']}\"" + (
                    f", with item \"{body['selected']}\" selected" if body.get("selected") else "") + ".)"

            def started(proc: subprocess.Popen) -> None:
                self.proc = proc

            for event in ai.design(self.ws, text, session=self.session, started=started):
                if event["type"] == "done":
                    # A failed resume must not poison the next request.
                    self.session = "" if event["error"] else event["session"] or self.session
                yield event
        finally:
            self.proc = None
            self.busy.release()

    def stop(self) -> None:
        proc = self.proc
        if proc and proc.poll() is None:
            proc.terminate()


class Handler(BaseHTTPRequestHandler):
    server_version = "gwbkit"
    protocol_version = "HTTP/1.1"
    app: App

    def log_message(self, *args: Any) -> None:
        pass

    # Only this computer's browser, in the tab the studio opened, gets in: the
    # Host check stops DNS rebinding, the cookie stops other local users, and
    # the header can't be sent by another website.
    def allowed(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        cookie = re.search(r"(?:^|;\s*)gwbkit=([\w-]+)", self.headers.get("Cookie") or "")
        ok = host in ("127.0.0.1", "localhost") and cookie and hmac.compare_digest(cookie.group(1), self.app.token)
        return bool(ok) and (self.command == "GET" or self.headers.get("X-Gwbkit") == "1")

    def send(self, data: bytes, kind: str, code: int = 200, **headers: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if kind.startswith("text/html"):
            self.send_header("Content-Security-Policy", POLICY)
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(data)

    def json(self, value: Any, code: int = 200) -> None:
        self.send(json.dumps(value, ensure_ascii=False).encode(), "application/json", code)

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if url.path == "/" and hmac.compare_digest(query.get("t", "").encode(), self.app.token.encode()) and host in ("127.0.0.1", "localhost"):
            self.send(b"", "text/plain", 303, Location="/", Set_Cookie=f"gwbkit={self.app.token}; HttpOnly; SameSite=Strict; Path=/")
            return
        if not self.allowed():
            self.send(b"Open the studio with the link it printed when it started.", "text/plain; charset=utf-8", 403)
            return
        try:
            with self.app.lock:
                if url.path == "/":
                    self.send((pages.ASSETS / "studio.html").read_bytes(), "text/html; charset=utf-8")
                elif url.path == "/preview":
                    self.send(self.app.preview(query.get("screen", "")).encode(), "text/html; charset=utf-8")
                elif url.path == "/api/state":
                    self.json(self.app.state())
                elif url.path == "/api/screen":
                    self.json(self.app.screen(query.get("name", "")))
                elif url.path == "/api/export":
                    name = pages.slug(self.app.ws.name)
                    self.send(self.app.export(), "application/zip", Content_Disposition=f'attachment; filename="{name}.zip"')
                else:
                    self.send(b"Not found", "text/plain", 404)
        except (LoadError, OSError) as e:
            if url.path == "/preview":
                self.send(str(e).encode(), "text/plain; charset=utf-8", 422)
            else:
                self.json({"error": str(e)}, 422)

    def do_POST(self) -> None:
        size = int(self.headers.get("Content-Length") or 0)
        if not self.allowed() or not 0 <= size <= MAX_BODY:
            self.close_connection = True
            self.json({"error": "not allowed"}, 403)
            return
        try:
            body = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            self.json({"error": "that request wasn't JSON"}, 400)
            return
        path = urlsplit(self.path).path
        if path == "/api/chat":
            self.stream(body)
            return
        try:
            if path == "/api/stop":
                self.app.stop()
                self.json({})
                return
            with self.app.lock:
                if path == "/api/screen":
                    self.json(self.app.save(body))
                elif path == "/api/start":
                    self.json(self.app.start(str(body.get("title") or "").strip(), str(body.get("area") or "")))
                elif path in ("/api/undo", "/api/delete"):
                    getattr(self.app.ws, path[5:])(str(body.get("name") or ""))
                    self.json({})
                elif path == "/api/theme":
                    self.app.ws.set(theme="dark" if body.get("theme") == "dark" else "light")
                    self.json({})
                elif path == "/api/fresh":
                    self.app.session = ""
                    self.json({})
                else:
                    self.json({"error": "not found"}, 404)
        except (LoadError, OSError) as e:
            self.json({"error": str(e)}, 422)

    def stream(self, body: Dict[str, Any]) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            for event in self.app.chat(body):
                self.wfile.write(json.dumps(event, ensure_ascii=False).encode() + b"\n")
                self.wfile.flush()
        except (LoadError, OSError) as e:
            try:
                self.wfile.write(json.dumps({"type": "done", "error": True, "text": str(e)}).encode() + b"\n")
            except OSError:
                self.app.stop()     # the tab was closed


def serve(ws: Workspace, port: int) -> ThreadingHTTPServer:
    app = App(ws)
    handler = type("StudioHandler", (Handler,), {"app": app})
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    except OSError as e:
        raise LoadError(f"can't use port {port}: {e.strerror}. Try another --port") from e
    server.daemon_threads = True
    server.app = app        # type: ignore[attr-defined]
    return server


def run(ws: Workspace, port: int, browser: bool) -> int:
    server = serve(ws, port)
    link = f"http://127.0.0.1:{server.server_address[1]}/?t={server.app.token}"     # type: ignore[attr-defined]
    print(f"Studio: {link}\nPress Ctrl+C to stop.", flush=True)
    if browser:
        webbrowser.open(link)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.app.stop()   # type: ignore[attr-defined]
        server.server_close()
    return 0
