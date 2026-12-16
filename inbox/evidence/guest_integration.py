"""Browser → loopback application → synthetic E-utilities transport."""
import argparse
import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs

from .. import guest_pubmed
from ..guest_server import GuestServer
from ..test_guest_pubmed import A, B, C, Reply, page, summaries


def respond(request, timeout):
    args = parse_qs(request.data.decode())
    if request.full_url == guest_pubmed.BASE + "esummary.fcgi":
        ids = args["id"][0].split(",")
        if ids == [C, A]:
            time.sleep(timeout + 0.2)
        return summaries(ids, **{A: dict(uid=A, title="=甲<img>", source="虚构期刊",
                                         pubdate="2025 Jan", authors=[dict(name="练习作者")],
                                         articleids=[dict(idtype="doi", value="10.1234/test")])})
    assert request.full_url == guest_pubmed.BASE + "esearch.fcgi"
    term = args["term"][0]
    if term == '=甲,"一"':
        assert "datetype" not in args
        return page([A, B])
    if term == "甲" * 299 + "𠮷":
        return page([A, B])
    if term == "摘要超时":
        return page([C, A])
    if term == '"sleep duration" AND "working memory"':
        assert args["datetype"] == ["crdt"]
        assert args["mindate"] == ["2025/01/01"] and args["maxdate"] == ["2025/01/03"]
        return page([A, B])
    if term == '"sleep quality"':
        assert "datetype" not in args
        return page([A, B])
    if term.endswith(' AND "headache"[tiab]'):
        assert "night shift work" in term.lower() and "migraine" in term.lower()
        assert args["mindate"] == ["2025/01/01"] and args["maxdate"] == ["2025/01/03"]
        return page([A, B])
    if term == "二":
        assert args["datetype"] == ["crdt"]
        assert args["mindate"] == ["2025/01/01"] and args["maxdate"] == ["2025/01/03"]
        return page([B, C])
    if term == "diabetes AND hypertension":
        assert args["mindate"] == ["2025/01/01"] and args["maxdate"] == ["2025/01/03"]
        return page([])
    if term == "空":
        return page([])
    if term == "截断":
        return page([str(int(A) + i) for i in range(50)], 51)
    if term == "部分":
        return page([B], 2)
    if term == "限流":
        raise HTTPError("", 429, "", {}, None)
    if term == "异常":
        raise HTTPError("", 503, "", {}, None)
    if term == "超时":
        raise TimeoutError
    if term == "缺失":
        return Reply({})
    if term == "坏标识":
        return page(["../"], 1)
    if term == "延迟":
        time.sleep(0.4)
        return page([])
    raise AssertionError


def zotero_journey():
    from tempfile import TemporaryDirectory
    from cryptography.fernet import Fernet
    from ..guest_zotero import GuestZotero, OAuth
    from ..test_guest_zotero import Provider, Response, ORIGIN

    class Consent(Provider):
        attempts = 0

        def open(self, request, **kwargs):
            if request.full_url.endswith("/oauth/request"):
                self.user = ("11", "22", "33")[self.attempts // 3]
                self.attempts += 1
            if 'oauth_verifier="invalid"' in request.headers.get("Authorization", ""):
                return Response("", 403)
            return super().open(request, **kwargs)

    provider = Consent()
    ids = [str(800001 + i) for i in range(17)]
    rows = {i: dict(uid=i, title="Paper " + i, source="Synthetic") for i in ids}

    def upstream(request, timeout):
        args = parse_qs(request.data.decode())
        if request.full_url == guest_pubmed.BASE + "esearch.fcgi":
            if args["term"] == ["simulate-revocation"]:
                provider.revoked.add("11")
                return page([])
            assert args["term"] == ["seventeen"] and args["datetype"] == ["crdt"]
            assert args["mindate"] == ["2022/02/28"] and args["maxdate"] == ["2024/02/29"]
            return page(ids)
        assert request.full_url == guest_pubmed.BASE + "esummary.fcgi"
        assert args["id"] == [",".join(ids)]
        return summaries(ids, **rows)

    with TemporaryDirectory() as tmp, patch("inbox.guest_zotero_api.build_opener", return_value=provider), \
            patch.object(guest_pubmed, "build_opener") as opener:
        opener.return_value.open.side_effect = upstream
        service = GuestZotero(Path(tmp) / "state", Fernet.generate_key(), ORIGIN, OAuth("app", "fixture"))
        with GuestServer(zotero=service) as server:
            # Chromium permits Secure cookies on loopback. Only this test uses HTTP.
            service.origin = "http://" + server.host
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                subprocess.run(["node", Path(__file__).with_name("guest_zotero_browser.cjs"),
                                service.origin + "/"], check=True, timeout=90)
            finally:
                server.shutdown()
                thread.join()
        assert opener.return_value.open.call_count == 13 and provider.attempts == 7
        assert len(provider.writes) == 36
        assert not provider.libraries["33"]["items"] and not provider.libraries["33"]["collections"]
        for user in ("11", "22"):
            library = provider.libraries[user]
            collection, = library["collections"]
            assert collection["data"]["name"].startswith("待筛" + user + " · ")
            assert len(library["items"]) == 17
            assert {r["data"]["extra"] for r in library["items"]} == {"PMID: " + i for i in ids}
            assert all(r["data"]["collections"] == [collection["key"]] for r in library["items"])
        for request in provider.requests:
            data = request.data or b""
            assert b"private-local" not in data and b"seventeen" not in data
        print("1280 + 360, 13 PubMed calls, 36 writes, 17 items per library")


def recovery_journey(width, scenario="", *, once=False):
    from ..test_guest_zotero import GuestTest

    fixture = GuestTest()
    try:
        fixture.setUp()
        origin = fixture.service.origin = "http://" + fixture.server.host
        if not scenario:
            fixture.provider.fail["Paper 102"] = "before"
        ids = ["101", "102"]

        def upstream(request, timeout):
            args = parse_qs(request.data.decode())
            if request.full_url == guest_pubmed.BASE + "esearch.fcgi":
                if scenario == "upstream":
                    raise TimeoutError
                if args["term"] == ["revoke"]:
                    fixture.provider.revoked.add("11")
                return page(ids)
            assert request.full_url == guest_pubmed.BASE + "esummary.fcgi"
            return summaries(ids, **{i: dict(uid=i, title="Paper " + i) for i in ids})

        fixture.pubmed.side_effect = upstream
        subprocess.run(["node", Path(__file__).with_name("guest_zotero_browser.cjs"),
                        origin + "/", str(width), scenario, *(["--once"] if once else [])],
                       check=True, timeout=45)
        if scenario:
            failed = scenario == "upstream"
            assert fixture.pubmed.call_count == (1 if failed else 2)
            assert len(fixture.provider.writes) == (0 if failed else 3)
            items = fixture.provider.libraries["11"]["items"]
            assert [row["data"]["extra"] for row in items] == ([] if failed else ["PMID: 101", "PMID: 102"])
            print(width, "once" if once else "saved", scenario, "batch and exports passed")
            return
        assert fixture.pubmed.call_count == 10
        assert len(fixture.provider.libraries["11"]["items"]) == 2
        assert len(fixture.provider.writes) == 4  # collection, two creates and one failed attempt
        print(width, "reload, retry, concurrent tabs, CSV, lost response and revocation passed")
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-port", type=int)
    parser.add_argument("--zotero", action="store_true")
    parser.add_argument("--recovery", action="store_true")
    args = parser.parse_args()
    if args.recovery:
        for width in (1280, 360):
            recovery_journey(width)
            for scenario in ("control", "gateway", "truncated", "aborted", "upstream"):
                recovery_journey(width, scenario)
                recovery_journey(width, scenario, once=True)
        raise SystemExit
    if args.zotero:
        zotero_journey()
        raise SystemExit
    port = args.model_port
    with GuestServer(model_port=port) as server, patch.object(guest_pubmed, "build_opener") as opener:
        opener.return_value.open.side_effect = respond
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            subprocess.run(["node", Path(__file__).with_name("guest_live_browser.cjs"),
                            "--server", f"http://{server.host}/",
                            *(["--inference"] if port else [])], check=True, timeout=300)
            terms = [parse_qs(call.args[0].data.decode())["term"][0]
                     for call in opener.return_value.open.call_args_list
                     if call.args[0].full_url == guest_pubmed.BASE + "esearch.fcgi"]
            assert sum(t.endswith(' AND "headache"[tiab]') for t in terms) == (2 if port else 0)
            # One confirmed edit per viewport and theme, despite double clicks.
            assert terms.count('"sleep duration" AND "working memory"') == 4
            assert terms.count('"sleep quality"') == 4
            # A fast double click and an intentional repeat in each of four contexts.
            assert terms.count("diabetes AND hypertension") == 8
        finally:
            server.shutdown()
            thread.join()
