"""Disposable loopback rehearsal. Requires isolation and an authenticated gateway for remote use."""
import argparse
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from inbox.__main__ import Handler, InboxServer
from inbox.test_today import fixture
from inbox.worker import Worker


class TrialHandler(Handler):
    timeout = 10

    def send_header(self, keyword, value):
        # Chromium sends Origin: null on form POST under no-referrer.
        if keyword == "Referrer-Policy":
            value = "same-origin"
        super().send_header(keyword, value)

    def log_message(self, *args):
        # Keep request targets out of the operator's console.
        pass

    def allowed_host(self):
        if self.headers.get_all("Host") == [self.server.authority]:
            return True
        self.send_error(403)
        return False

    def do_GET(self):
        if urlsplit(self.path).path not in {
            "/", "/today", "/search", "/style.css", "/theme.js", "/today.js", "/reading.js"
        }:
            self.send_error(404)
            return
        super().do_GET()

    def do_POST(self):
        if (self.path not in {"/decision", "/batch", "/undo"}
                or self.headers.get_all("Origin") != ["http://" + self.server.authority]
                or self.headers.get_all("Sec-Fetch-Site", ["same-origin"]) != ["same-origin"]):
            self.send_error(403)
            return
        super().do_POST()

    def send_content(self, body, content_type, status=200, **kwargs):
        if content_type.startswith("text/html"):
            banner = '<body><aside role="note">离线评测 · 合成数据 · 仅开放筛选与撤销</aside>'
            body = body.replace(b"<body>", banner.encode(), 1)
        super().send_content(body, content_type, status, **kwargs)


@contextmanager
def trial(port=0):
    with TemporaryDirectory(prefix="radar-trial-") as tmp:
        store = fixture(Path(tmp) / "trial.sqlite3")
        # The UI needs the offline flags. Never start a worker thread.
        with InboxServer(port, store, Worker(store, None, 0, offline=True)) as server:
            server.authority = f"127.0.0.1:{server.server_port}"
            server.RequestHandlerClass = TrialHandler
            server.daemon_threads = False  # Drain requests before removing the database.
            yield server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0)
    with trial(parser.parse_args().port) as server:
        print(f"离线评测 http://{server.authority}/today", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
