"""Exercise the weekly history with disposable databases and loopback HTTP only."""
from contextlib import ExitStack
from datetime import UTC, datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright

from inbox.__main__ import InboxServer
from inbox.evidence.issue125_browser import check, snapshot
from inbox.monitor import Monitor
from inbox.store import Store
from inbox.test_citations import record
from inbox.test_read_scope import publish_fixture
from inbox.test_standard_review import replay_sequence
from inbox.test_today import fixture
from inbox.test_zotero import run_server
from inbox.weekly import generate, monday
from inbox.worker import Worker


def main():
    output = Path(__file__).with_name("issue137")
    output.mkdir(exist_ok=True)
    with TemporaryDirectory() as tmp, sync_playwright() as pw, ExitStack() as stack:
        store = fixture(Path(tmp) / "synthetic.db")
        week = monday(datetime.now(UTC).date())
        shared = store.work_id("900000003")
        private = store.work_id("900000002")
        generate(store.for_topic(2), week)
        generate(store, week)
        store.revise_triage(shared, 1, "priority", "合成队列研究，人工复核纳入依据")
        publish_fixture(store, ("europepmc", "forward", record("europepmc", "MED:900000001", pmid="900000001")))
        replay_sequence(Monitor(store))
        generate(store, week)
        owner = InboxServer(0, store, Worker(store, None, 0, offline=True))
        reader = InboxServer(0, Store(store.path, read_only=True), None, read_only_topic=1)
        for server in (owner, reader):
            stack.callback(run_server(server))
        base = f"http://127.0.0.1:{owner.server_port}"
        limited = f"http://127.0.0.1:{reader.server_port}"
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"))
        stack.callback(browser.close)
        print(browser.version)
        before = snapshot(store)
        plain = browser.new_page(java_script_enabled=False)
        plain.set_default_timeout(5000)
        plain.goto(limited + "/today")
        plain.get_by_role("link", name="课题周报").focus()
        plain.keyboard.press("Enter")
        plain.wait_for_url("**/weekly")
        plain.get_by_role("link", name="v1", exact=True).click()
        plain.locator(f'a[href*="work={shared}"]').first.focus()
        plain.keyboard.press("Enter")
        plain.wait_for_selector("#receipt")
        assert "收录" in plain.locator("#receipt").inner_text()
        assert all(secret not in plain.content() for secret in ("课题 B", "略过", "Synthetic Journal"))
        for target in ("/weekly?topic=2", "/weekly?topic=2&topic=1", "/weekly?topic=2&revision=1",
                       f"/weekly?revision=2&work={private}", f"/fulltext/{private}", "/monitoring"):
            assert plain.request.get(limited + target).status == 404
        for target in ("/weekly", "/decision"):
            assert plain.request.post(limited + target, form={"work": shared}).status == 403
        for width in (1360, 375):
            for scheme in ("light", "dark"):
                tab = browser.new_page(viewport=dict(width=width, height=900), color_scheme=scheme)
                tab.goto(base + f"/weekly?work={shared}")
                check(tab)
                assert "新增引用 · 1" in tab.locator(".panels").inner_text()
                assert tab.locator("#receipt li").count() == 7
                tab.screenshot(path=output / f"{width}-{scheme}.png", full_page=True)
                tab.select_option("select[name=topic]", "2")
                tab.get_by_role("button", name="查看", exact=True).click()
                tab.wait_for_url("**/weekly?topic=2*")
                assert "略过" in tab.locator(".panels").inner_text()
                tab.close()
        assert before == snapshot(store)
        with store.connection(write=True) as db:
            db.execute("UPDATE work SET reader_merge_review=1 WHERE id=?", (shared,))
        assert plain.reload().status == 404
        assert plain.request.get(limited + "/weekly?revision=2").status == 404
        plain.goto(limited + "/weekly")
        assert "暂无可见周报" in plain.content() and "收录" not in plain.content()
        print("PASS")


if __name__ == "__main__":
    main()
