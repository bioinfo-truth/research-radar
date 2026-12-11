"""Serve the Research Radar inbox on loopback."""

import argparse
import fcntl
import logging
import re
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from .classification import TYPES, validate_tags
from .demo import DEMO
from .monitor import Monitor
from .monitor_web import monitoring_page, recommendations_page, zotero_page
from .pubmed import PubMed
from .standards_web import STANDARDS_PAGES, standards_page
from .store import Store, TRACKING_INTERVAL
from .triage_model import LocalModel
from .web import ARRIVALS, FILTERS, catalog, catalog_url, inbox_url, page
from .worker import Worker
from .zotero import FulltextUnavailable, IdentityReview, ZoteroSync, configure as configure_zotero, match
from .zotero_api import ZoteroError, ZoteroRetryableError

CSS = Path(__file__).with_name("style.css").read_bytes()
MESSAGES = {"saved": "主题已保存。", "queued": "回溯已排队，请刷新采集记录查看结果。",
            "incremental-queued": "增量检查已排队，请刷新采集记录查看结果。",
            "retried": "任务已重新排队。", "decided": "筛选决定已保存。", "demo": "已载入公开示例。",
            "seed": "课题种子已保存。", "citation": "一层引文采集已排队，请刷新查看逐组结果。",
            "citation-retried": "引文采集已重新排队。", "triage": "阅读建议已修订。",
            "triage-retried": "失败的自动初筛已重新排队。", "tracking": "跟踪名单已更新，下轮入队时生效。",
            "zotero-queued": "Zotero 同步已排队，请刷新查看结果。", "classification": "共享分类已保存。"}


def selected(value):
    return value if value in FILTERS else "all"


def arrival_filter(value):
    return value if value in ARRIVALS else "all"


def classification_filters(values):
    kinds = values.get("type", ["all"])
    if len(kinds) != 1 or (kinds[0] != "all" and kinds[0] not in TYPES):
        raise ValueError("无效的文献一级类型。")
    return {"literature_type": kinds[0], "tags": validate_tags(values.get("tag", ()))}


class InboxServer(ThreadingHTTPServer):
    def __init__(self, port, store, worker, *, zotero=None):
        super().__init__(("127.0.0.1", port), Handler)
        self.hosts = {f"{host}:{self.server_port}" for host in ("127.0.0.1", "localhost")}
        self.store = store
        self.worker = worker
        self.zotero = zotero
        self.token = secrets.token_urlsafe(32)


class Handler(BaseHTTPRequestHandler):
    def allowed_host(self):
        if self.headers.get("Host") in self.server.hosts:
            return True
        self.send_error(403)
        return False

    def send_content(self, body, content_type, status=200, *, filename=None, retry_after=0):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if filename:
            self.send_header("Content-Disposition", f'inline; filename="{filename}"')
        if retry_after:
            self.send_header("Retry-After", str(retry_after))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def render(self, view, message="", error=False, *, history=False, arrival="all", topic_id=1,
               literature_type="all", tags=(), citation_detail=None):
        worker = self.server.worker
        body = page(self.server.store.for_topic(topic_id), view, self.server.token, message, error, worker.interval,
                    history=history, model_version=worker.model.version if worker.model else None,
                    offline=worker.offline, tracking_interval=worker.tracking_interval, arrival=arrival,
                    zotero=self.server.zotero, literature_type=literature_type, tags=tags,
                    citation_detail=citation_detail)
        self.send_content(body.encode(), "text/html; charset=utf-8", 400 if error else 200)

    def render_catalog(self, message="", error=False, **classification):
        body = catalog(self.server.store, csrf=self.server.token, message=message, error=error, **classification)
        self.send_content(body.encode(), "text/html; charset=utf-8", 400 if error else 200)

    def personal_zotero_item_location(self, work_id):
        zotero = self.server.zotero
        if not zotero or not zotero.library.startswith("users/") or work_id >= 2**63:
            return None
        store, library = self.server.store, zotero.library
        try:
            binding = store.zotero_open_binding(work_id, library)
            if not binding:
                return None
            key = binding["item_key"]
            try:
                item = zotero.api.item(key)
            except ZoteroRetryableError:
                if store.zotero_open_binding(work_id, library) != binding:
                    return None
                raise
            if not item:
                return None
            ids = {kind: binding[kind] for kind in ("pmid", "doi") if binding[kind]}
            match([item], ids, "", key)
            owner = item["library"]
            if owner["type"] != "user" or str(owner["id"]) != library.removeprefix("users/"):
                return None
            root = owner["links"]["alternate"]["href"]
            slug = re.fullmatch(r"https://(?:www\.)?zotero\.org/([A-Za-z0-9_.-]+)/?", root)
            if not slug or slug[1] in (".", "..") or store.zotero_open_binding(work_id, library) != binding:
                return None
            return f"{root.rstrip('/')}/items/{key}"
        except ZoteroRetryableError:
            raise
        except (IdentityReview, ZoteroError, KeyError, TypeError, ValueError):
            return None

    def do_GET(self):
        if not self.allowed_host():
            return
        url = urlsplit(self.path)
        if url.path == "/style.css":
            self.send_content(CSS, "text/css; charset=utf-8")
        elif url.path == "/recommendations":
            saved = parse_qs(url.query).get("notice") == ["saved"]
            body = recommendations_page(self.server.store, self.server.token, "推荐操作已保存。" if saved else "")
            self.send_content(body.encode(), "text/html; charset=utf-8")
        elif url.path == "/monitoring":
            self.send_content(monitoring_page(self.server.store).encode(), "text/html; charset=utf-8")
        elif url.path == "/monitoring/zotero":
            zotero = self.server.zotero
            body = zotero_page(self.server.store, zotero.library if zotero else None)
            self.send_content(body.encode(), "text/html; charset=utf-8")
        elif url.path in STANDARDS_PAGES:
            self.send_content(standards_page(url.path).encode(), "text/html; charset=utf-8")
        elif url.path in ("/", "/catalog"):
            params = parse_qs(url.query)
            try:
                classification = classification_filters(params)
            except ValueError:
                self.send_error(400)
                return
            message = MESSAGES.get(params.get("notice", [""])[0], "")
            if url.path == "/catalog":
                self.render_catalog(message, **classification)
                return
            topic = params.get("topic", ["1"])
            if topic not in (["1"], ["2"]):
                self.send_error(404)
                return
            detail = params.get("citation_run")
            if detail and (len(detail) != 1 or not re.fullmatch(r"[1-9][0-9]{0,18}", detail[0])):
                self.send_error(400)
                return
            self.render(selected(params.get("filter", ["all"])[0]), message,
                        history=bool(detail) or params.get("scope") == ["history"],
                        arrival=arrival_filter(params.get("arrival", ["all"])[0]), topic_id=int(topic[0]),
                        citation_detail=int(detail[0]) if detail else None,
                        **classification)
        elif (item := re.fullmatch(r"/zotero-item/([1-9][0-9]{0,18})", url.path)):
            try:
                location = self.personal_zotero_item_location(int(item[1]))
            except ZoteroRetryableError as error:
                when = f"等待约 {error.retry_after} 秒后" if error.retry_after else "稍后"
                detail = f"{error} 请{when}刷新此页，或返回收件箱再次点击「Zotero 条目」。"
                self.send_content(detail.encode(), "text/plain; charset=utf-8", error.status,
                                  retry_after=error.retry_after)
                return
            if not location:
                self.send_error(404, "Zotero item unavailable")
                return
            self.send_response(303)
            self.send_header("Location", location)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
        elif (attachment := re.fullmatch(r"/fulltext/([1-9][0-9]{0,18})", url.path)):
            zotero = self.server.zotero
            work_id = int(attachment[1])
            store = self.server.store
            body = None
            try:
                if zotero and work_id < 2**63:
                    library = zotero.library
                    binding = store.zotero_open_binding(work_id, library, pdf=True)
                    if binding:
                        body = zotero.open_pdf(work_id, report_unavailable=True)
                        if body and store.zotero_open_binding(work_id, library, pdf=True) != binding:
                            body = None
            except FulltextUnavailable as error:
                self.send_content(str(error).encode(), "text/plain; charset=utf-8", error.status,
                                  retry_after=error.retry_after)
                return
            except ValueError:
                body = None
            if body:
                self.send_content(body, "application/pdf", filename="fulltext.pdf")
            else:
                self.send_content("全文当前不可用。请返回收件箱刷新状态。".encode(),
                                  "text/plain; charset=utf-8", 404)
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
            values = parse_qs(self.rfile.read(size).decode(), max_num_fields=24, errors="strict")
            if values.get("topic", ["1"]) not in (["1"], ["2"]):
                raise ValueError
            data = {key: items[0] for key, items in values.items()}
            classification = classification_filters(values)
        except ValueError:
            self.send_error(400)
            return
        if not secrets.compare_digest(data.get("csrf", "").encode(), self.server.token.encode()):
            self.send_error(403)
            return

        view = selected(data.get("filter", "all"))
        history = data.get("scope") == "history"
        arrival = arrival_filter(data.get("arrival"))
        topic_id = int(data.get("topic", "1"))
        store = self.server.store.for_topic(topic_id)
        zotero = self.server.zotero
        path = urlsplit(self.path).path
        if path == "/recommendation-action":
            try:
                required = ("recommendation", "action", "event", "profile", "assessment")
                if any(len(values.get(key, ())) != 1 for key in required):
                    raise ValueError("缺少有效的推荐操作参数。")
                Monitor(store).act(int(data["recommendation"]), data["action"],
                                   expected_event=int(data["event"]), expected_profile=int(data["profile"]),
                                   expected_assessment=data["assessment"],
                                   topic_id=topic_id if "topic" in data else None)
            except ValueError as error:
                body = recommendations_page(store, self.server.token, str(error), error=True)
                self.send_content(body.encode(), "text/html; charset=utf-8", 400)
                return
            self.send_response(303)
            self.send_header("Location", "/recommendations?notice=saved")
            self.end_headers()
            return
        from_catalog = path == "/classification" and values.get("catalog") == ["1"]
        try:
            if self.server.worker.offline and path in (
                    "/backfill", "/incremental", "/retry", "/citations", "/citation-retry"):
                raise ValueError("离线模式已暂停网络采集。")
            if path == "/topic":
                store.save(data, expected_version=int(data["version"]))
                notice = "saved"
            elif path == "/demo":
                if topic_id != 1:
                    raise ValueError("公开示例用于空的主题 A。")
                store.save(DEMO, expected_version=0)
                notice = "demo"
            elif path == "/backfill":
                store.enqueue("backfill", expected_version=int(data["version"]))
                notice = "queued"
            elif path == "/incremental":
                store.enqueue("incremental", expected_version=int(data["version"]), manual=True)
                notice = "incremental-queued"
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
                store.decide(data["work"], data["decision"], zotero_library=zotero.library if zotero else None)
                if zotero:
                    zotero.wake.set()
                notice = "decided"
            elif path in ("/zotero-sync", "/zotero-fetch"):
                fetch_pdf = path == "/zotero-fetch"
                if not zotero or (fetch_pdf and not zotero.free_pdf):
                    raise ValueError("当前未启用对应的 Zotero 操作。")
                if zotero.api.denied:
                    raise ValueError("Zotero 已拒绝访问，修复权限后重启收件箱。")
                store.queue_zotero(int(data["work"]), zotero.library, fetch_pdf=fetch_pdf)
                zotero.wake.set()
                notice = "zotero-queued"
            elif path == "/triage":
                tier = "auto" if data.get("reset") == "1" else data["tier"]
                store.revise_triage(data["work"], int(data["version"]), tier, data.get("reason", ""))
                notice = "triage"
            elif path == "/triage-retry":
                model = self.server.worker.model
                store.retry_triage(int(data["version"]), model.version if model else None)
                notice = "triage-retried"
            elif path == "/classification":
                store.revise_classification(data["work"], data["literature_type"], values.get("literature_tag", ()),
                                            expected_snapshot=data.get("classification_snapshot"),
                                            catalog=from_catalog)
                notice = "classification"
            else:
                self.send_error(404)
                return
        except KeyError:
            self.send_error(400)
            return
        except ValueError as error:
            if from_catalog:
                self.render_catalog(str(error), error=True, **classification)
            else:
                self.render(view, str(error), error=True, history=history, arrival=arrival, topic_id=topic_id,
                            **classification)
            return
        if path != "/classification":
            self.server.worker.wake.set()
        location = catalog_url(**classification, notice=notice) if from_catalog else inbox_url(
            view, history=history, notice=notice, arrival=arrival, topic_id=topic_id, **classification)
        self.send_response(303)
        self.send_header("Location", location)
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
    parser.add_argument("--zotero", choices=("read", "write"), help="enable Zotero matching or matching and writes")
    parser.add_argument("--zotero-linked-root", type=Path, help="authorized directory for Zotero linked PDFs")
    parser.add_argument("--zotero-free-dir", type=Path, help="private scratch parent for free PDF acquisition")
    options = parser.parse_args()
    if min(options.interval_seconds, options.tracking_interval_seconds) < 0 or not 0 <= options.port <= 65535:
        parser.error("invalid interval or port")
    if options.offline and options.interval_seconds:
        parser.error("--offline cannot be combined with periodic collection")
    if (options.offline and options.zotero or options.zotero_linked_root and not options.zotero
            or options.zotero_free_dir and options.zotero != "write"):
        parser.error("Zotero requires online mode. A free PDF scratch directory requires --zotero write.")
    if bool(options.model_url) != bool(options.model_name):
        parser.error("--model-url and --model-name must be specified together")
    try:
        model = LocalModel(options.model_url, options.model_name) if options.model_url else None
        api, free_pdf = (configure_zotero(options.zotero_linked_root, options.zotero_free_dir)
                         if options.zotero else (None, None))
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
        zotero = ZoteroSync(store, api, writable=options.zotero == "write", free_pdf=free_pdf) if api else None
        if options.demo:
            with store.connection() as db:
                initial = not store.topic(db)
            if initial:
                store.save(DEMO, expected_version=0)
        client = None if options.offline else PubMed()
        worker = Worker(store, client, options.interval_seconds, model=model, offline=options.offline,
                        tracking_interval=options.tracking_interval_seconds)
        with InboxServer(options.port, store, worker, zotero=zotero) as server:
            thread = Thread(target=worker.run, daemon=True, name="inbox-worker")
            thread.start()
            if zotero:
                Thread(target=zotero.run, daemon=True, name="zotero-worker").start()
            print(f"Research Radar: http://127.0.0.1:{server.server_port}/", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                worker.stop.set()
                worker.wake.set()
                if zotero:
                    zotero.stop.set()
                    zotero.wake.set()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
