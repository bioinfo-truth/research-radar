"""Offline UI-3 checks. Only synthetic data and loopback HTTP."""
import os
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

from inbox.__main__ import InboxServer
from inbox.evidence.issue125_browser import check, snapshot
from inbox.store import Store
from inbox.test_today import fixture
from inbox.test_zotero import run_server
from inbox.worker import Worker


def check_filters(browser, base, store, shared, scripted):
    before = snapshot(store)
    tab = browser.new_page(java_script_enabled=scripted)
    tab.set_default_timeout(5000)
    tab.goto(base + f"/today?group=citation&work={shared}")
    day = tab.locator('input[name=day]').input_value()
    tab.locator("#evidence a").click()
    tab.wait_for_load_state()
    tab.locator('.inbox-heading a[href*="filter=included"]').click()
    tab.locator('.scope-nav a[href*="arrival=period"]').click()
    tab.locator(".classification-tools summary").click()
    tab.locator('.classification-counts a[href*="type=clinical"]').click()
    tab.locator('.classification-panel input[name=tag]').first.check()
    tab.locator(".classification-panel button").click()
    tab.wait_for_load_state()
    assert "tag" in parse_qs(urlsplit(tab.url).query)
    tab.locator('nav[aria-label="文献范围"] a').first.click()
    tab.reload()
    tab.get_by_text("返回今日发现", exact=True).click()
    tab.wait_for_load_state()
    params = parse_qs(urlsplit(tab.url).query)
    assert (params["day"], params["group"], params["work"]) == ([day], ["citation"], [str(shared)])
    assert tab.locator(".choices a[aria-current]").inner_text().startswith(f"#{shared} ")
    assert snapshot(store) == before
    tab.close()


def main():
    output = Path(__file__).with_name("issue135")
    output.mkdir(exist_ok=True)
    with TemporaryDirectory() as tmp, sync_playwright() as pw, ExitStack() as stack:
        path = Path(tmp) / "synthetic.db"
        store = fixture(path)
        shared = store.work_id("900000003")
        private = store.work_id("900000002")
        owner = InboxServer(0, store, Worker(store, None, 0, offline=True))
        reader = InboxServer(0, Store(path, read_only=True), None, read_only_topic=1)
        for server in (owner, reader):
            stack.callback(run_server(server))
        base = f"http://127.0.0.1:{owner.server_port}"
        limited = f"http://127.0.0.1:{reader.server_port}"
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"))
        stack.callback(browser.close)
        print(browser.version)
        before = snapshot(store)
        for scripted in (False, True):
            check_filters(browser, base, store, shared, scripted)
        plain = browser.new_page(java_script_enabled=False)
        plain.goto(limited + f"/today?work={shared}")
        assert plain.locator("#evidence li").count() == 4
        assert "课题 B" not in plain.content() and "略过" not in plain.content()
        for target in ("/today?topic=2", "/today?combined=1", f"/today?work={private}",
                       f"/fulltext/{private}", "/today?group=journal", "/?topic=2"):
            assert plain.request.get(limited + target).status == 404, target
        assert plain.request.post(limited + "/decision", form={"work": shared}).status == 403
        for width in (1360, 375):
            for scheme in ("light", "dark"):
                tab = browser.new_page(viewport=dict(width=width, height=900), color_scheme=scheme,
                                       reduced_motion="reduce")
                tab.goto(base + f"/today?group=search&work={shared}&switch=1")
                check(tab)
                assert tab.locator(".sweep").is_hidden()
                tab.screenshot(path=output / f"{width}-{scheme}.png", full_page=True)
                tab.close()
        page = browser.new_page()
        page.set_default_timeout(4000)
        page.goto(base + "/today")
        page.locator(".choices a").last.click()
        assert page.locator(".sweep.active").count() == 1
        page.reload()
        assert page.locator(".sweep").count() == 0
        page.locator('a.metric[href*="group=citation"]').click()
        page.locator(".choices a").focus()
        page.keyboard.press("Enter")
        page.locator("#evidence a").click()
        page.wait_for_load_state()
        assert page.locator(".paper:visible .paper-copy").get_attribute("id") == f"work-{shared}"
        page.keyboard.press("Space")
        assert page.locator("#preview").is_visible()
        page.keyboard.press("Escape")
        assert snapshot(store) == before
        stale = browser.new_page()
        stale.set_default_timeout(4000)
        stale.goto(page.url)
        with page.expect_navigation():
            page.keyboard.press("x")
        after_skip = snapshot(store)
        with stale.expect_navigation() as expired:
            stale.keyboard.press("x")
        assert expired.value.status == 400
        assert snapshot(store) == after_skip != before
        with store.connection() as db:
            assert dict(db.execute("SELECT topic_id,decision FROM topic_work WHERE work_id=?",
                                   (shared,))) == {1: "skipped", 2: "skipped"}
        with page.expect_navigation():
            page.keyboard.press("z")
        page.get_by_text("返回今日发现", exact=True).click()
        assert "group=citation" in page.url and f"work={shared}" in page.url
        with store.connection() as db:
            assert list(map(tuple, db.execute("SELECT topic_id,decision FROM topic_work WHERE work_id=? "
                                              "ORDER BY topic_id", (shared,)))) == [(1, "included"), (2, "skipped")]
        page.locator('a.metric[href*="group=new"]').click()
        page.locator("#evidence a").click()
        page.wait_for_load_state()
        stale.goto(page.url)
        with page.expect_navigation():
            page.keyboard.press("a")
        after_include = snapshot(store)
        with stale.expect_navigation() as expired:
            stale.keyboard.press("x")
        assert expired.value.status == 400 and snapshot(store) == after_include
        with store.connection() as db:
            assert db.execute("SELECT count(*) FROM topic_work WHERE topic_id=1 AND decision='included'").fetchone()[0] == 2
        with page.expect_navigation():
            page.keyboard.press("z")
        page.get_by_text("返回今日发现", exact=True).click()
        page.get_by_text("授权合计", exact=True).click()
        assert page.locator(".choices a").count() == 3
        page.get_by_text("课题 B", exact=True).click()
        assert page.locator(".choices a").count() == 2
        page.locator("#evidence a").click()
        page.wait_for_load_state()
        page.locator("nav").get_by_text("今日发现").click()
        assert "课题 B" in page.locator("h1").inner_text()
        page.goto(base + "/today?group=included")
        page.locator("#evidence a").click()
        page.wait_for_load_state()
        with page.expect_navigation():
            page.keyboard.press("x")
        page.get_by_text("返回今日发现", exact=True).click()
        assert page.locator(".choices a").count() == 0
        assert "已不符合" in page.locator(".choices").inner_text()
        print("PASS")


if __name__ == "__main__":
    main()
