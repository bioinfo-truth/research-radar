"""Single-process loopback application for the public PubMed guest page."""
import argparse
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from . import guest_agent, guest_pubmed
from .guest import build_live

ASSETS = {"index.html": "text/html", "theme.js": "text/javascript",
          "guest.js": "text/javascript", "style.css": "text/css"}


class GuestServer(ThreadingHTTPServer):
    def __init__(self, port=0, *, model_port=None, zotero=None):
        self.model_port = model_port
        self.zotero = zotero
        self.next_cleanup = time.monotonic() + 60
        with TemporaryDirectory() as directory:
            site = Path(directory) / "live"
            build_live(site)
            self.assets = {"/" + name: (mime, (site / name).read_bytes())
                           for name, mime in ASSETS.items()}
        if zotero:
            mime, page = self.assets["/index.html"]
            self.assets["/index.html"] = mime, page.replace(b"<html ", b'<html data-zotero="1" ', 1)
        self.connections = threading.BoundedSemaphore(16)
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"

    def service_actions(self):
        super().service_actions()
        if self.zotero and time.monotonic() >= self.next_cleanup:
            self.zotero.purge()
            self.next_cleanup = time.monotonic() + 60

    def server_close(self):
        super().server_close()
        if self.zotero:
            self.zotero.close()

    def process_request(self, request, client_address):
        if not self.connections.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()

    def handle_error(self, request, client_address):
        # Do not emit exception details or client addresses.
        pass


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.reply(code)

    def reply(self, code, mime="text/plain", body=b"", cookie=None, location=None):
        self.send_response_only(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("Connection", "close")
        self.send_header("Referrer-Policy", "no-referrer" if location else "same-origin")
        if location:
            self.send_header("Location", location)
        if cookie is not None:
            age = 86400 if cookie else 0
            self.send_header("Set-Cookie", f"__Host-rr={cookie}; Max-Age={age}; Path=/; Secure; HttpOnly; SameSite=Lax")
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        return (self.headers.get_all("Host") == [self.server.host]
                and not self.requestline.split()[1].startswith("//"))

    def session_cookie(self):
        values = [part.strip()[10:] for line in self.headers.get_all("Cookie", [])
                  for part in line.split(";") if part.strip().startswith("__Host-rr=")]
        if len(values) == 1 and re.fullmatch(r"[A-Za-z0-9_-]{43}", values[0]):
            return values[0]
        return ""

    def do_GET(self):
        if not self.allowed():
            return self.reply(403)
        if self.server.zotero and self.path.partition("?")[0] == "/api/zotero/callback":
            try:
                cookie = self.server.zotero.callback(self.session_cookie(), self.path.partition("?")[2])
            except Exception:
                return self.reply(303, location="/#zotero-error")
            return self.reply(303, cookie=cookie, location="/#zotero-connected")
        asset = self.server.assets.get("/index.html" if self.path == "/" else self.path)
        if not asset:
            return self.reply(404)
        self.reply(200, *asset)

    def do_POST(self):
        service = self.server.zotero
        if service:
            from .guest_zotero import Denied, ROUTES
        if self.path not in ("/api/pubmed/search", "/api/pubmed/suggest") and (
                not service or self.path not in ROUTES):
            return self.reply(404)
        origin = service.origin if service else "http://" + self.server.host
        if not self.allowed() or self.headers.get_all("Origin") != [origin]:
            return self.reply(403)
        sizes = self.headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in self.headers or "Content-Encoding" in self.headers
                or len(self.headers.get_all("Content-Type", [])) != 1
                or self.headers.get_content_type() != "application/json"
                or len(sizes) != 1 or not sizes[0].isascii() or not sizes[0].isdigit()
                or len(sizes[0]) > 4 or int(sizes[0]) > guest_pubmed.MAX_BODY):
            return self.reply(400)
        size = int(sizes[0])
        body = self.rfile.read(size)
        if len(body) != size:
            return self.reply(400)
        cookie = None
        if service and self.path in ROUTES:
            try:
                status, result, cookie = service.post(self.path, self.session_cookie(), body)
            except Denied:
                status, result = 403, {}
            except (ValueError, TypeError, RecursionError):
                status, result = 400, {}
            except Exception:
                status, result = 502, {}
        elif self.path == "/api/pubmed/suggest":
            status, result = guest_agent.handle_suggest(body, self.server.model_port)
        else:
            status, result = guest_pubmed.handle_search(body)
        self.reply(status, "application/json", json.dumps(result, ensure_ascii=False).encode(), cookie=cookie)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--model-port", type=int, help="isolated loopback llama-server port")
    parser.add_argument("--zotero", action="store_true", help="enable personal OAuth with server-side configuration")
    args = parser.parse_args()
    zotero = None
    if args.zotero:
        from .guest_zotero import GuestZotero, OAuth
        os.umask(0o077)
        zotero = GuestZotero(os.environ["RR_ZOTERO_DB"], os.environ["RR_ZOTERO_FERNET"].encode(),
                             os.environ["RR_ZOTERO_ORIGIN"],
                             OAuth(os.environ["RR_ZOTERO_CLIENT"], os.environ["RR_ZOTERO_SECRET"]))
    with GuestServer(args.port, model_port=args.model_port, zotero=zotero) as server:
        print(f"http://{server.host}/", flush=True)
        server.serve_forever()
