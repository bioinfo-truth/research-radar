"""Serve the Research Radar inbox on loopback."""

import argparse
import fcntl
import json
import logging
import re
import secrets
import sqlite3
from contextlib import ExitStack
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit

from .assistant import Questions
from .analysis_web import analysis_page
from .comparison import Comparisons
from .citation_schedule import CitationTimer
from .classification import TYPES, validate_tags
from .demo import DEMO
from .graph_web import page as graph_page
from .monitor import Monitor
from .monitor_web import journal_window_page, monitoring_page, recommendations_page, zotero_page
from .pubmed import PubMed
from .standards_review import review_status, source_id_for_detail
from .standards_web import DEFAULT_CATALOG, FILTER_STATES, directory_params, standards_page
from .store import CitationRunUnavailable, Store, TRACKING_INTERVAL
from .subscriptions import snapshot, update_journal
from .subscriptions_web import page as subscriptions_page
from .today_web import page as today_page
from .triage_model import LocalModel
from .web import ARRIVALS, FILTERS, Navigation, catalog, catalog_url, inbox_url, page
from .weekly import generate
from .weekly_web import page as weekly_page
from .worker import Worker
from .zotero import FulltextUnavailable, IdentityReview, ZoteroSync, configure as configure_zotero, match
from .zotero_api import ZoteroError, ZoteroRetryableError

CSS = Path(__file__).with_name("style.css").read_bytes()
TODAY_SCRIPT = Path(__file__).with_name("today.js").read_bytes()
THEME = Path(__file__).with_name("theme.js").read_bytes()
ASSISTANT = Path(__file__).with_name("assistant.js").read_bytes()
READING = Path(__file__).with_name("reading.js").read_bytes()
VIEW_KEYS = {"topic", "scope", "filter", "arrival", "type", "tag"}
READER_PAGES = frozenset(("/", "/assistant", "/assistant.js", "/catalog", "/graph", "/weekly", "/subscriptions", "/today",
                          "/today.js", "/analysis", "/style.css", "/theme.js", "/reading.js", "/search"))
RESOURCE_PATH = re.compile(r"/(zotero-item|fulltext)/([1-9][0-9]{0,18})")
MESSAGES = {"noted": "已添加课题笔记。", "undone": "已撤销筛选决定。",
            "saved": "主题已保存。", "queued": "回溯已排队，请刷新采集记录查看结果。",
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


def inbox_context(params, topic_id, default_topic=1, standard_route=False):
    if "topic" not in params:
        return None
    context = inbox_url(selected(params.get("filter", ["all"])[0]), topic_id=topic_id,
                        history=params.get("scope") == ["history"],
                        arrival=arrival_filter(params.get("arrival", ["all"])[0]),
                        **classification_filters(params))
    if standard_route or context != inbox_url(topic_id=default_topic):
        return context
    return None


class InboxServer(ThreadingHTTPServer):
    def __init__(self, port, store, worker, *, zotero=None, read_only_topic=None,
                 standards_catalog=DEFAULT_CATALOG, citation_timer=None):
        scoped = read_only_topic is not None
        if store.read_only != scoped or (scoped and (
                read_only_topic not in store.topic_ids() or worker is not None
                or (zotero and (zotero.store is not store or zotero.writable or zotero.free_pdf)))):
            raise ValueError("只读收件箱需要有效的课题、只读数据库和只读资源配置。")
        super().__init__(("127.0.0.1", port), Handler)
        self.hosts = {f"{host}:{self.server_port}" for host in ("127.0.0.1", "localhost")}
        self.comparisons = Comparisons()
        self.questions = Questions()
        self.store = store
        self.worker = worker
        self.zotero = zotero
        self.read_only_topic = read_only_topic
        self.standards_catalog = standards_catalog
        self.citation_timer = None if scoped else citation_timer
        self.token = secrets.token_urlsafe(32) if read_only_topic is None else None


class Handler(BaseHTTPRequestHandler):
    def log_request(self, code="-", size="-"):
        # Evidence questions and replay identifiers do not belong in access logs.
        route = getattr(self, "path", "").partition("?")[0]
        if route in ("/analysis", "/assistant"):
            self.log_message('"%s %s" %s %s', self.command, route, code, size)
        else:
            super().log_request(code, size)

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
                         "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def unavailable(self):
        self.send_content("当前不可用。".encode(), "text/plain; charset=utf-8", 404)

    def render(self, view, message="", error=False, *, history=False, arrival="all", topic_id=1,
               literature_type="all", tags=(), citation_detail=None, origin=""):
        worker = self.server.worker
        body = page(self.server.store.for_topic(topic_id), view, self.server.token, message, error,
                    worker.interval if worker else 0,
                    history=history, model_version=worker.model.version if worker and worker.model else None,
                    offline=bool(worker and worker.offline),
                    tracking_interval=worker.tracking_interval if worker and not worker.stop.is_set() else 0,
                    citation_timer=self.server.citation_timer,
                    arrival=arrival,
                    zotero=self.server.zotero, literature_type=literature_type, tags=tags,
                    citation_detail=citation_detail, origin=origin)
        self.send_content(body.encode(), "text/html; charset=utf-8", 400 if error else 200)

    def render_catalog(self, message="", error=False, **classification):
        body = catalog(self.server.store, csrf=self.server.token, message=message, error=error,
                       topic_id=self.server.read_only_topic, **classification)
        self.send_content(body.encode(), "text/html; charset=utf-8", 400 if error else 200)

    def personal_zotero_item_location(self, work_id):
        zotero = self.server.zotero
        if not zotero or not zotero.library.startswith("users/") or work_id >= 2**63:
            return None
        store, library = self.server.store, zotero.library
        scope = self.server.read_only_topic
        try:
            binding = store.zotero_open_binding(work_id, library, topic_id=scope)
            if not binding:
                return None
            key = binding["item_key"]
            try:
                item = zotero.api.item(key)
            except ZoteroRetryableError:
                if store.zotero_open_binding(work_id, library, topic_id=scope) != binding:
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
            if (not slug or slug[1] in (".", "..")
                    or store.zotero_open_binding(work_id, library, topic_id=scope) != binding):
                return None
            return f"{root.rstrip('/')}/items/{key}"
        except ZoteroRetryableError:
            raise
        except (IdentityReview, ZoteroError, KeyError, TypeError, ValueError):
            return None

    def subscriptions(self, target, navigation, error=""):
        worker = self.server.worker
        model = snapshot(target, interval=worker.interval if worker else 0,
                         tracking_interval=worker.tracking_interval if worker else 0,
                         offline=not worker or worker.offline)
        body = subscriptions_page(model, navigation, csrf=self.server.token, message=error, error=bool(error))
        self.send_content(body.encode(), "text/html; charset=utf-8", 400 if error else 200)

    def do_GET(self):
        if not self.allowed_host():
            return
        url = urlsplit(self.path)
        scope = self.server.read_only_topic
        params = parse_qs(url.query, keep_blank_values=scope is not None or url.path in ("/analysis", "/assistant"))
        resource = RESOURCE_PATH.fullmatch(url.path)
        standard_route = url.path in self.server.standards_catalog.paths
        if standard_route:
            params = parse_qs(url.query, keep_blank_values=True)
        topic_values = {str(i): i for i in ((scope,) if scope is not None else self.server.store.topic_ids())}
        if scope is not None and (
                (url.path not in READER_PAGES and not standard_route and not resource)
                or params.get("topic", [str(scope)]) != [str(scope)]):
            self.unavailable()
            return
        if standard_route or url.path in ("/assistant", "/graph", "/weekly", "/subscriptions", "/today", "/analysis",
                                           "/recommendations", "/monitoring", "/monitoring/journal-window", "/monitoring/zotero"):
            topics = params.get("topic", [str(scope or 1)])
            if len(topics) != 1 or topics[0] not in topic_values:
                self.unavailable()
                return
            target = self.server.store.for_topic(topic_values[topics[0]])
            try:
                context = inbox_context(params, target.topic_id, scope or 1, standard_route)
            except ValueError:
                self.send_error(400)
                return
            navigation = Navigation.for_store(target, context)
        if url.path == "/subscriptions":
            self.subscriptions(target, navigation)
        elif url.path in ("/weekly", "/graph"):
            try:
                render = graph_page if url.path == "/graph" else weekly_page
                body = render(target, navigation, params)
            except (ValueError, OverflowError, PermissionError):
                self.unavailable()
                return
            self.send_content(body.encode(), "text/html; charset=utf-8")
        elif url.path == "/today":
            try:
                body = today_page(target, navigation, params,
                                  bool(self.server.worker and self.server.worker.tracking_interval))
            except (ValueError, PermissionError):
                self.unavailable()
                return
            self.send_content(body.encode(), "text/html; charset=utf-8")
        elif url.path == "/search":
            query = params.get("q", [""])[0].strip().casefold()
            matches = []
            for paper in self.server.store.catalog(topic_id=scope):
                if query in " ".join(paper[key] or "" for key in ("title", "pmid", "doi")).casefold():
                    for topic in paper["topics"]:
                        matches.append(dict(title=paper["title"], topic=topic,
                                            url=inbox_url(topic_id=topic, history=True) + f'#work-{paper["id"]}'))
            self.send_content(json.dumps(matches).encode(), "application/json")
        elif url.path == "/today.js":
            self.send_content(TODAY_SCRIPT, "text/javascript; charset=utf-8")
        elif url.path == "/reading.js":
            self.send_content(READING, "text/javascript; charset=utf-8")
        elif url.path == "/theme.js":
            self.send_content(THEME, "text/javascript; charset=utf-8")
        elif url.path == "/style.css":
            self.send_content(CSS, "text/css; charset=utf-8")
        elif url.path == "/assistant.js":
            self.send_content(ASSISTANT, "text/javascript; charset=utf-8")
        elif url.path == "/assistant":
            try:
                library = self.server.zotero.library if self.server.zotero else None
                body = self.server.questions.page(target, library, params, self.server.comparisons)
            except (LookupError, ValueError, OverflowError, PermissionError):
                self.unavailable()
                return
            self.send_content(body.encode(), "text/html; charset=utf-8")
        elif url.path == "/analysis":
            if set(params) - VIEW_KEYS - {"factor", "metric", "result"}:
                self.unavailable()
                return
            try:
                body = analysis_page(target, self.server.zotero.library if self.server.zotero else None, navigation,
                                     params, self.server.comparisons)
            except (LookupError, ValueError):
                self.unavailable()
                return
            self.send_content(body.encode(), "text/html; charset=utf-8")
        elif url.path == "/recommendations":
            saved = params.get("notice") == ["saved"]
            body = recommendations_page(self.server.store, self.server.token, "推荐操作已保存。" if saved else "",
                                        navigation=navigation)
            self.send_content(body.encode(), "text/html; charset=utf-8")
        elif url.path == "/monitoring":
            self.send_content(monitoring_page(self.server.store, navigation).encode(), "text/html; charset=utf-8")
        elif url.path == "/monitoring/journal-window":
            window_params = parse_qs(url.query, keep_blank_values=True)
            if set(window_params) - VIEW_KEYS != {"day"} or len(window_params["day"]) != 1:
                self.unavailable()
                return
            try:
                body = journal_window_page(self.server.store, window_params["day"][0], navigation)
            except (ValueError, OverflowError):
                self.unavailable()
                return
            self.send_content(body.encode(), "text/html; charset=utf-8")
        elif url.path == "/monitoring/zotero":
            zotero = self.server.zotero
            body = zotero_page(self.server.store, zotero.library if zotero else None, navigation)
            self.send_content(body.encode(), "text/html; charset=utf-8")
        elif standard_route:
            status = params.get("status", ["all"])
            if len(status) != 1 or status[0] not in FILTER_STATES:
                self.send_error(400)
                return
            review = None
            source_id = source_id_for_detail(url.path)
            if source_id is not None:
                with self.server.store.connection() as db:
                    review = review_status(db, source_id)
            self.send_content(standards_page(url.path, catalog=self.server.standards_catalog,
                                             status=status[0], return_url=navigation.return_url,
                                             header=navigation.header("标准"), review=review).encode(),
                              "text/html; charset=utf-8")
        elif url.path in ("/", "/catalog"):
            try:
                classification = classification_filters(params)
            except ValueError:
                self.send_error(400)
                return
            message = MESSAGES.get(params.get("notice", [""])[0], "") if scope is None else ""
            if url.path == "/catalog":
                self.render_catalog(message, **classification)
                return
            topics = params.get("topic", [str(1 if scope is None else scope)])
            if len(topics) != 1 or topics[0] not in topic_values:
                self.send_error(404)
                return
            detail = params.get("citation_run")
            if detail:
                if len(detail) != 1 or not re.fullmatch(r"[1-9][0-9]{0,18}", detail[0]) or int(detail[0]) >= 2**63:
                    if scope is not None:
                        self.unavailable()
                    else:
                        self.send_error(400)
                    return
            try:
                self.render(selected(params.get("filter", ["all"])[0]), message,
                            history=bool(detail) or params.get("scope") == ["history"],
                            arrival=arrival_filter(params.get("arrival", ["all"])[0]), topic_id=topic_values[topics[0]],
                            origin=params.get("origin", [""])[0], citation_detail=int(detail[0]) if detail else None,
                            **classification)
            except CitationRunUnavailable:
                self.unavailable()
        elif resource and resource[1] == "zotero-item":
            try:
                location = self.personal_zotero_item_location(int(resource[2]))
            except ZoteroRetryableError as error:
                if scope is not None:
                    self.unavailable()
                    return
                when = f"等待约 {error.retry_after} 秒后" if error.retry_after else "稍后"
                detail = f"{error} 请{when}刷新此页，或返回收件箱再次点击「Zotero 条目」。"
                self.send_content(detail.encode(), "text/plain; charset=utf-8", error.status,
                                  retry_after=error.retry_after)
                return
            if not location:
                if scope is not None:
                    self.unavailable()
                else:
                    self.send_error(404, "Zotero item unavailable")
                return
            self.send_response(303)
            self.send_header("Location", location)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
        elif resource:
            zotero = self.server.zotero
            work_id = int(resource[2])
            store = self.server.store
            body = None
            try:
                if zotero and work_id < 2**63:
                    library = zotero.library
                    binding = store.zotero_open_binding(work_id, library, pdf=True, topic_id=scope)
                    if binding:
                        body = zotero.open_pdf(work_id, report_unavailable=True, topic_id=scope)
                        if body and store.zotero_open_binding(work_id, library, pdf=True, topic_id=scope) != binding:
                            body = None
            except FulltextUnavailable as error:
                if scope is not None:
                    self.unavailable()
                    return
                self.send_content(str(error).encode(), "text/plain; charset=utf-8", error.status,
                                  retry_after=error.retry_after)
                return
            except ValueError:
                body = None
            if body:
                self.send_content(body, "application/pdf", filename="fulltext.pdf")
            elif scope is not None:
                self.unavailable()
            else:
                self.send_content("全文当前不可用。请返回收件箱刷新状态。".encode(),
                                  "text/plain; charset=utf-8", 404)
        else:
            self.send_error(404)

    def do_POST(self):
        if not self.allowed_host():
            return
        if self.server.read_only_topic is not None:
            self.send_content("只读收件箱禁止写入。".encode(), "text/plain; charset=utf-8", 403)
            return
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            self.send_error(415)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 40000:
                raise ValueError
            path = urlsplit(self.path).path
            reading_fields = {"/decision": {"work", "revision", "decision"}, "/batch": {"revision", "decision"},
                              "/undo": {"action"}, "/note": {"work", "body"}}
            reading = path in reading_fields
            values = parse_qs(self.rfile.read(size).decode(), max_num_fields=124 if path == "/batch" else 24,
                              keep_blank_values=reading or path == "/subscriptions/journal", errors="strict")
            if path in ("/subscriptions/journal", "/topic", "/seed", "/seed-tracking") and any(
                    len(v) != 1 for k, v in values.items() if k != "tag" or path == "/subscriptions/journal"):
                raise ValueError
            if reading and (set(values) - VIEW_KEYS - {"csrf", "origin"} - reading_fields[path]
                            or "topic" not in values or any(
                    len(v) != 1 for k, v in values.items()
                    if k != "tag" and not (path == "/batch" and k == "revision"))):
                raise ValueError
            topic_ids = {str(i): i for i in self.server.store.topic_ids()}
            destination, = values.get("topic", ["1"])
            if destination not in topic_ids:
                raise ValueError
            data = {key: items[0] for key, items in values.items()}
            classification = classification_filters(values)
        except ValueError:
            self.send_error(400)
            return
        if not secrets.compare_digest(data.get("csrf", "").encode(), self.server.token.encode()):
            self.send_error(403)
            return

        if path == "/subscriptions/journal":
            try:
                update_journal(self.server.store, data)
            except ValueError as error:
                self.subscriptions(self.server.store, Navigation.for_store(self.server.store), str(error))
                return
            self.send_response(303)
            self.send_header("Location", "/subscriptions")
            self.end_headers()
            return

        view = selected(data.get("filter", "all"))
        history = data.get("scope") == "history"
        arrival = arrival_filter(data.get("arrival"))
        topic_id = topic_ids[destination]
        store = self.server.store.for_topic(topic_id)
        zotero = self.server.zotero
        url = urlsplit(self.path)
        path = url.path
        if path == "/recommendation-action":
            # The query describes the source inbox. Only the form selects a destination.
            try:
                params = parse_qs(url.query, keep_blank_values=True, errors="strict", max_num_fields=24)
                source, = params.get("topic", ["1"])
                origin = self.server.store.for_topic(topic_ids[source])
                context = inbox_context(params, origin.topic_id)
            except (KeyError, ValueError):
                self.send_error(400)
                return
            try:
                required = ("recommendation", "action", "event", "profile", "assessment")
                if any(len(values.get(key, ())) != 1 for key in required):
                    raise ValueError("缺少有效的推荐操作参数。")
                Monitor(store).act(int(data["recommendation"]), data["action"],
                                   expected_event=int(data["event"]), expected_profile=int(data["profile"]),
                                   expected_assessment=data["assessment"],
                                   topic_id=topic_id if "topic" in data else None)
            except ValueError as error:
                body = recommendations_page(self.server.store, self.server.token, str(error), error=True,
                                            navigation=Navigation.for_store(origin, context))
                self.send_content(body.encode(), "text/html; charset=utf-8", 400)
                return
            self.send_response(303)
            query = urlencode([("notice", "saved"), *directory_params(context)])
            self.send_header("Location", "/recommendations?" + query)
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
                                   data["tracking"] == "1", data.get("tracking_reason", ""),
                                   expected_revision=int(data["tracking_revision"]))
                notice = "tracking"
            elif path == "/citations":
                store.enqueue_citation(expected_version=int(data["version"]))
                notice = "citation"
            elif path == "/citation-retry":
                store.retry_citation(int(data["run_id"]))
                notice = "citation-retried"
            elif path in ("/decision", "/batch", "/undo"):
                library = zotero.library if zotero else None
                if path == "/undo":
                    if not re.fullmatch("[1-9][0-9]{0,17}", data["action"]):
                        raise ValueError("无效操作。")
                    store.apply_reading(undo=int(data["action"]), zotero_library=library)
                    notice = "undone"
                else:
                    if path == "/decision" and (not data["work"].isdecimal() or
                            not data["revision"].startswith(f'{destination}.{data["work"]}.')):
                        raise ValueError("文献与阅读记录不符。")
                    store.apply_reading(values.get("revision", ()), data["decision"], zotero_library=library)
                    notice = "decided"
                if zotero:
                    zotero.wake.set()
            elif path == "/note":
                if not re.fullmatch("[1-9][0-9]{0,18}", data["work"]):
                    raise ValueError("无效文献。")
                store.add_note(int(data["work"]), data.get("body", ""))
                notice = "noted"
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
                            origin=data.get("origin", ""), **classification)
            return
        if path not in ("/classification", "/topic", "/seed", "/seed-tracking") and not reading:
            self.server.worker.wake.set()
        location = catalog_url(**classification, notice=notice) if from_catalog else inbox_url(
            view, history=history, notice=notice, arrival=arrival, topic_id=topic_id,
            origin=data.get("origin", ""), **classification)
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
    parser.add_argument("--citation-timer", nargs=5, metavar=("TOPIC", "PMID", "TIMER", "SERVICE", "RUNNER_SHA256"),
                        help="read a project-bound systemd user timer for one seed")
    parser.add_argument("--demo", action="store_true", help="save the public example topic in a new inbox")
    parser.add_argument("--offline", action="store_true", help="disable all network collection")
    parser.add_argument("--read-only-topic", type=int,
                        help="serve only the selected topic from an existing database, without workers")
    parser.add_argument("--model-url", help="loopback llama-server URL, e.g. http://127.0.0.1:18177")
    parser.add_argument("--model-name", help="exact model alias including its revision")
    parser.add_argument("--zotero", choices=("read", "write"), help="enable Zotero matching or matching and writes")
    parser.add_argument("--zotero-linked-root", type=Path, help="authorized directory for Zotero linked PDFs")
    parser.add_argument("--zotero-free-dir", type=Path, help="private scratch parent for free PDF acquisition")
    parser.add_argument("--weekly", nargs=2, metavar=("TOPIC", "MONDAY"),
                        help="generate one offline weekly report and exit")
    options = parser.parse_args()
    if options.weekly and (not options.offline or options.read_only_topic is not None or options.demo
                           or options.model_url or not options.db.expanduser().is_file()):
        parser.error("--weekly requires --offline and an existing owner database")
    if min(options.interval_seconds, options.tracking_interval_seconds) < 0 or not 0 <= options.port <= 65535:
        parser.error("invalid interval or port")
    if options.offline and options.interval_seconds:
        parser.error("--offline cannot be combined with periodic collection")
    if (options.offline and options.zotero or options.zotero_linked_root and not options.zotero
            or options.zotero_free_dir and options.zotero != "write"):
        parser.error("Zotero requires online mode. A free PDF scratch directory requires --zotero write.")
    if bool(options.model_url) != bool(options.model_name):
        parser.error("--model-url and --model-name must be specified together")
    read_only = options.read_only_topic is not None
    if read_only and (options.demo or options.interval_seconds or options.model_url or options.zotero == "write"
                      or options.citation_timer):
        parser.error("--read-only-topic cannot be combined with demo, collection, a citation timer, model or Zotero writes")
    try:
        citation_timer = CitationTimer.parse(*options.citation_timer) if options.citation_timer else None
        model = LocalModel(options.model_url, options.model_name) if options.model_url else None
        api, free_pdf = (configure_zotero(options.zotero_linked_root, options.zotero_free_dir)
                         if options.zotero else (None, None))
    except ValueError as error:
        parser.error(str(error))
    options.db = options.db.expanduser().resolve()
    with ExitStack() as stack:
        if not read_only:
            options.db.parent.mkdir(parents=True, exist_ok=True)
            lock = stack.enter_context(options.db.with_suffix(options.db.suffix + ".lock").open("a"))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                parser.error("another inbox process is using this database")
        try:
            store = Store(options.db, read_only=read_only)
            if options.weekly:
                key, day = options.weekly
                versions = generate(store.for_topic(int(key)), date.fromisoformat(day))
                print(json.dumps(dict(zip(("owner", "reader"), versions))))
                return
            if read_only:
                store.for_topic(options.read_only_topic)
        except (ValueError, sqlite3.OperationalError) as error:
            parser.error(str(error))
        zotero = ZoteroSync(store, api, writable=options.zotero == "write", free_pdf=free_pdf) if api else None
        if options.demo:
            with store.connection() as db:
                initial = not store.topic(db)
            if initial:
                store.save(DEMO, expected_version=0)
        worker = None
        if not read_only:
            client = None if options.offline else PubMed()
            worker = Worker(store, client, options.interval_seconds, model=model, offline=options.offline,
                            tracking_interval=options.tracking_interval_seconds)
        with InboxServer(options.port, store, worker, zotero=zotero, read_only_topic=options.read_only_topic,
                         citation_timer=citation_timer) as server:
            if worker:
                Thread(target=worker.run, daemon=True, name="inbox-worker").start()
            if zotero and not read_only:
                Thread(target=zotero.run, daemon=True, name="zotero-worker").start()
            print(f"Research Radar: http://127.0.0.1:{server.server_port}/", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                if worker:
                    worker.stop.set()
                    worker.wake.set()
                if zotero and not read_only:
                    zotero.stop.set()
                    zotero.wake.set()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
