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


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-port", type=int)
    port = parser.parse_args().model_port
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
