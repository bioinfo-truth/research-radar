"""Serve the Research Radar inbox on loopback."""

import argparse
import fcntl
import logging
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from .demo import DEMO
from .pubmed import PubMed
from .store import Store, TRACKING_INTERVAL
from .triage_model import LocalModel
from .web import ARRIVALS, FILTERS, inbox_url, page
from .worker import Worker

CSS = Path(__file__).with_name("style.css").read_bytes()
MESSAGES = {"saved": "主题已保存。", "queued": "回溯已排队，请刷新采集记录查看结果。",
            "retried": "任务已重新排队。", "decided": "筛选决定已保存。", "demo": "已载入公开示例。",
            "seed": "课题种子已保存。", "citation": "一层引文采集已排队，请刷新查看逐组结果。",
            "citation-retried": "引文采集已重新排队。", "triage": "阅读建议已修订。",
            "triage-retried": "失败的自动初筛已重新排队。", "tracking": "跟踪名单已更新，下轮入队时生效。"}


def selected(value):
    return value if value in FILTERS else "all"


def arrival_filter(value):
    return value if value in ARRIVALS else "all"


class InboxServer(ThreadingHTTPServer):
    def __init__(self, port, store, worker):
        super().__init__(("127.0.0.1", port), Handler)
        self.hosts = {f"{host}:{self.server_port}" for host in ("127.0.0.1", "localhost")}
        self.store = store
        self.worker = worker
        self.token = secrets.token_urlsafe(32)


class Handler(BaseHTTPRequestHandler):
    def allowed_host(self):
        if self.headers.get("Host") in self.server.hosts:
            return True
        self.send_error(403)
        return False

    def send_content(self, body, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def render(self, view, message="", error=False, *, history=False, arrival="all"):
        worker = self.server.worker
        body = page(self.server.store, view, self.server.token, message, error, worker.interval,
                    history=history, model_version=worker.model.version if worker.model else None,
                    offline=worker.offline, tracking_interval=worker.tracking_interval, arrival=arrival)
        self.send_content(body.encode(), "text/html; charset=utf-8", 400 if error else 200)

    def do_GET(self):
        if not self.allowed_host():
            return
        url = urlsplit(self.path)
        if url.path == "/style.css":
            self.send_content(CSS, "text/css; charset=utf-8")
        elif url.path == "/":
            params = parse_qs(url.query)
            self.render(selected(params.get("filter", ["all"])[0]),
                        MESSAGES.get(params.get("notice", [""])[0], ""),
                        history=params.get("scope") == ["history"],
                        arrival=arrival_filter(params.get("arrival", ["all"])[0]))
        else:
            self.send_error(404)

    def do_POST(self):
        if not self.allowed_host():
            return
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            self.send_error(415)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 40000:
                raise ValueError
            values = parse_qs(self.rfile.read(size).decode(), max_num_fields=16, errors="strict")
            data = {key: items[0] for key, items in values.items()}
        except ValueError:
            self.send_error(400)
            return
        if not secrets.compare_digest(data.get("csrf", "").encode(), self.server.token.encode()):
            self.send_error(403)
            return

        view = selected(data.get("filter", "all"))
        history = data.get("scope") == "history"
        arrival = arrival_filter(data.get("arrival"))
        store = self.server.store
        try:
            path = urlsplit(self.path).path
            if self.server.worker.offline and path in ("/backfill", "/retry", "/citations", "/citation-retry"):
                raise ValueError("离线模式已暂停网络采集。")
            if path == "/topic":
                store.save(data, expected_version=int(data["version"]))
                notice = "saved"
            elif path == "/demo":
                store.save(DEMO, expected_version=0)
                notice = "demo"
            elif path == "/backfill":
                store.enqueue("backfill", expected_version=int(data["version"]))
                notice = "queued"
            elif path == "/retry":
                store.retry(int(data["run_id"]))
                notice = "retried"
            elif path == "/seed":
                store.add_seed(data, expected_version=int(data["version"]))
                notice = "seed"
            elif path == "/seed-tracking":
                if data["tracking"] not in ("0", "1"):
                    raise ValueError("无效的跟踪设置。")
                store.set_tracking(int(data["seed_id"]), int(data["version"]),
                                   data["tracking"] == "1", data.get("tracking_reason", ""))
                notice = "tracking"
            elif path == "/citations":
                store.enqueue_citation(expected_version=int(data["version"]))
                notice = "citation"
            elif path == "/citation-retry":
                store.retry_citation(int(data["run_id"]))
                notice = "citation-retried"
            elif path == "/decision":
                store.decide(data["work"], data["decision"])
                notice = "decided"
            elif path == "/triage":
                tier = "auto" if data.get("reset") == "1" else data["tier"]
                store.revise_triage(data["work"], int(data["version"]), tier, data.get("reason", ""))
                notice = "triage"
            elif path == "/triage-retry":
                model = self.server.worker.model
                store.retry_triage(int(data["version"]), model.version if model else None)
                notice = "triage-retried"
            else:
                self.send_error(404)
                return
        except KeyError:
            self.send_error(400)
            return
        except ValueError as error:
            self.render(view, str(error), error=True, history=history, arrival=arrival)
            return
        self.server.worker.wake.set()
        self.send_response(303)
        self.send_header("Location", inbox_url(view, history=history, notice=notice, arrival=arrival))
        self.end_headers()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(".rr-inbox/inbox.sqlite3"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--interval-seconds", type=int, default=0, help="enable periodic checks (0 disables)")
    parser.add_argument("--tracking-interval-seconds", type=int, default=TRACKING_INTERVAL,
                        help="forward citation timer (default: 86400 seconds; 0 disables)")
    parser.add_argument("--demo", action="store_true", help="save the public example topic in a new inbox")
    parser.add_argument("--offline", action="store_true", help="disable all network collection")
    parser.add_argument("--model-url", help="loopback llama-server URL, e.g. http://127.0.0.1:18177")
    parser.add_argument("--model-name", help="exact model alias including its revision")
    options = parser.parse_args()
    if min(options.interval_seconds, options.tracking_interval_seconds) < 0 or not 0 <= options.port <= 65535:
        parser.error("invalid interval or port")
    if options.offline and options.interval_seconds:
        parser.error("--offline cannot be combined with periodic collection")
    if bool(options.model_url) != bool(options.model_name):
        parser.error("--model-url and --model-name must be specified together")
    try:
        model = LocalModel(options.model_url, options.model_name) if options.model_url else None
    except ValueError as error:
        parser.error(str(error))
    options.db = options.db.expanduser().resolve()
    options.db.parent.mkdir(parents=True, exist_ok=True)
    with options.db.with_suffix(options.db.suffix + ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("another inbox process is using this database")
        store = Store(options.db)
        if options.demo:
            with store.connection() as db:
                initial = not store.topic(db)
            if initial:
                store.save(DEMO, expected_version=0)
        client = None if options.offline else PubMed()
        worker = Worker(store, client, options.interval_seconds, model=model, offline=options.offline,
                        tracking_interval=options.tracking_interval_seconds)
        with InboxServer(options.port, store, worker) as server:
            thread = Thread(target=worker.run, daemon=True, name="inbox-worker")
            thread.start()
            print(f"Research Radar: http://127.0.0.1:{server.server_port}/", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                worker.stop.set()
                worker.wake.set()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
