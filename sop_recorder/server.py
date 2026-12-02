"""Localhost HTTP server for the SOP editor page.

Bound to 127.0.0.1 only. Every request needs the per-run random token, and the
Host header must be ours (blocks other web pages and DNS-rebinding tricks).
"""
import hmac
import json
import logging
import os
import secrets
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import export
from .session import Session, load_config, save_config

log = logging.getLogger(__name__)
EDITOR = Path(__file__).with_name("editor.html")
MAX_BODY = 64 * 1024 * 1024
MAX_STEPS = 2000


def default_export_folder():
    docs = Path.home() / "Documents"
    return str(docs if docs.is_dir() else Path.home())


class HttpError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


class Handler(BaseHTTPRequestHandler):
    server_version = "SOPRecorder"

    def log_message(self, fmt, *args):
        log.debug("%s - %s", self.address_string(), fmt % args)

    # ---- plumbing ----------------------------------------------------------
    def _guard(self):
        app = self.server.app
        if self.headers.get("Host", "") not in app.hosts:
            raise HttpError(403, "Bad host")
        origin = self.headers.get("Origin")
        if origin and origin not in app.origins:
            raise HttpError(403, "Bad origin")
        parts = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if not hmac.compare_digest(q.get("t", ""), app.token):
            raise HttpError(403, "Bad token")
        return parts.path, q

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise HttpError(413, "Too large")
        return self.rfile.read(n) if n else b""

    def _json_body(self):
        try:
            return json.loads(self._body() or b"{}")
        except ValueError:
            raise HttpError(400, "Bad JSON")

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' blob: data:; "
                             "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                             "frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _handle(self, fn):
        try:
            path, q = self._guard()
            fn(path, q)
        except HttpError as e:
            self._json({"error": str(e)}, e.code)
        except (ValueError, FileNotFoundError) as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            log.exception("request failed: %s", self.path)
            self._json({"error": str(e) or "Server error"}, 500)

    def do_GET(self):
        self._handle(self._get)

    def do_POST(self):
        self._handle(self._post)

    # ---- routes ------------------------------------------------------------
    def _get(self, path, q):
        if path == "/editor":
            self._send(200, EDITOR.read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/session":
            self._json(Session.load(q.get("s")).data)
        elif path == "/api/img":
            sess = Session.load(q.get("s"))
            self._send(200, sess.image_path(q.get("f")).read_bytes(), "image/png")
        elif path == "/api/config":
            cfg = load_config()
            self._json({"folder": cfg.get("exportFolder") or default_export_folder(),
                        "formats": cfg.get("formats") or ["pdf"],
                        "open": cfg.get("openFolder", True)})
        else:
            raise HttpError(404, "Not found")

    def _post(self, path, q):
        app = self.server.app
        if path == "/api/session":
            sess = Session.load(q.get("s"))
            sess.update_from_editor(self._json_body())
            self._json(sess.data)
        elif path == "/api/img":
            Session.load(q.get("s")).replace_image(q.get("f"), self._body())
            self._json({"ok": True})
        elif path == "/api/choose-folder":
            initial = self._json_body().get("initial") or default_export_folder()
            self._json({"path": app.choose_folder(initial)})
        elif path == "/api/export/start":
            d = Session.load(q.get("s")).dir / "_export"
            shutil.rmtree(d, ignore_errors=True)
            d.mkdir()
            self._json({"ok": True})
        elif path == "/api/export/img":
            sess = Session.load(q.get("s"))
            i = int(q.get("i", "-1"))
            if not 0 <= i < MAX_STEPS:
                raise HttpError(400, "Bad index")
            png = self._body()
            if not png.startswith(b"\x89PNG"):
                raise HttpError(400, "Not a PNG")
            (sess.dir / "_export" / f"{i:04}.png").write_bytes(png)
            self._json({"ok": True})
        elif path == "/api/export/finish":
            self._json(self._finish_export(Session.load(q.get("s")), self._json_body()))
        else:
            raise HttpError(404, "Not found")

    def _finish_export(self, sess, opts):
        folder = str(opts.get("folder") or "").strip()
        if not folder or not os.path.isabs(folder) or not os.path.isdir(folder):
            raise HttpError(400, f"Folder not found: {folder}")
        stage = sess.dir / "_export"
        steps = sess.steps
        images = [stage / f"{i:04}.png" for i in range(len(steps))]
        if not steps or not all(p.is_file() for p in images):
            raise HttpError(400, "Export images are missing; try again")
        formats = [f for f in opts.get("formats") or [] if f in export.FORMATS]
        try:
            files = export.write_outputs(folder, sess.data["title"], sess.data.get("created"),
                                         [s["description"] for s in steps], images, formats)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        cfg = load_config()
        cfg.update(exportFolder=folder, formats=formats, openFolder=bool(opts.get("open")))
        save_config(cfg)
        if opts.get("open"):
            os.startfile(folder)
        return {"files": files}


class EditorServer:
    def __init__(self, choose_folder):
        """choose_folder(initial) -> path or None; called from a server thread."""
        self.token = secrets.token_urlsafe(24)
        self.choose_folder = choose_folder
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.httpd.app = self
        self.port = self.httpd.server_address[1]
        self.hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.origins = {f"http://{h}" for h in self.hosts}
        threading.Thread(target=self.httpd.serve_forever, name="sop-http", daemon=True).start()

    def url(self, sid):
        return f"http://127.0.0.1:{self.port}/editor?s={sid}&t={self.token}"

    def shutdown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
