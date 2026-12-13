"""Offline UI-2 checks, using disposable synthetic A/B topics and a loopback PDF."""
import os
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright

from inbox.__main__ import InboxServer
from inbox.classification import classification_snapshot
from inbox.evidence.issue125_browser import check, fixture, snapshot
from inbox.store import Store
from inbox.test_zotero import FixtureLibrary, LoopbackAPI, run_server
from inbox.worker import Worker
from inbox.zotero import ZoteroSync


def check_resume(tab, store, url, private, shared):
    mobile = tab(viewport=dict(width=375, height=812))
    before = snapshot(store)
    mobile.goto(url)
    mobile.locator(f'.candidate a[href="#work-{private}"]').click()
    mobile.get_by_text("返回列表", exact=True).click()
    mobile.reload()
    assert mobile.url.endswith("#candidates")
    assert mobile.locator(".candidate a[aria-current]").get_attribute("href") == f"#work-{private}"
    assert mobile.locator(".paper:visible .paper-copy").get_attribute("id") == f"work-{private}"
    assert snapshot(store) == before
    with mobile.expect_navigation():
        mobile.keyboard.press("x")
    changes = store.reading_actions()[0]["changes"]
    assert [(c["work"], c["before"], c["after"]) for c in changes] == [(private, "pending", "skipped")]
    assert [paper["id"] for paper in store.view("included")[2]] == [shared]
    with mobile.expect_navigation():
        mobile.keyboard.press("z")
    mobile.close()

    store.add_note(private, "Synthetic reading position A\n" * 24)
    desktop = tab(viewport=dict(width=1100, height=620))
    desktop.goto(url)
    desktop.locator(f'.candidate a[href="#work-{private}"]').click()
    notes = desktop.locator(".paper:visible .notes")
    notes.locator("summary").click()
    detail = desktop.locator(".reading")
    offset = detail.evaluate("el => {el.scrollTop = el.scrollHeight; return el.scrollTop}")
    assert offset > 0
    desktop.locator('.topics [data-topic="2"]').click()
    assert not notes.evaluate("el => el.open")
    desktop.locator('.topics [data-topic="1"]').click()
    assert desktop.locator(".paper:visible .paper-copy").get_attribute("id") == f"work-{private}"
    assert notes.evaluate("el => el.open")
    assert detail.evaluate("el => el.scrollTop") == offset
    desktop.reload()
    assert notes.evaluate("el => el.open")
    assert detail.evaluate("el => el.scrollTop") == offset
    desktop.goto(url + f"#work-{shared}")
    assert desktop.locator(".paper:visible .paper-copy").get_attribute("id") == f"work-{shared}"
    assert not notes.evaluate("el => el.open")
    desktop.close()


def main():
    output = Path(__file__).with_name("issue133")
    output.mkdir(exist_ok=True)
    with TemporaryDirectory() as directory, sync_playwright() as pw, ExitStack() as stack:
        path = Path(directory) / "fixture.sqlite3"
        store = fixture(path)
        shared = store.work_id("900000003")
        private = store.work_id("900000001")
        for paper in store.view("all")[2]:
            store.revise_classification(paper["id"], "clinical", ["clinical", "rct"],
                                        expected_snapshot=classification_snapshot(paper))
        library = FixtureLibrary()
        stack.callback(run_server(library))
        library.parent(key="SHARED22", pmid="900000003", doi=None)
        library.attachment(key="SHPDF222", parentItem="SHARED22")
        api = LoopbackAPI(library.base, library_type="user")
        with store.connection(write=True) as db:
            db.execute("""INSERT INTO zotero_sync(work_id,library,state,item_key,attachment_key,pmid)
                          VALUES (?,?,'ready','SHARED22','SHPDF222','900000003')""", (shared, api.library))
        owner = InboxServer(0, store, Worker(store, None, 0, offline=True))
        scoped = Store(path, read_only=True)
        reader = InboxServer(0, scoped, None, read_only_topic=1, zotero=ZoteroSync(scoped, api))
        for server in (owner, reader):
            stack.callback(run_server(server))
        base = f"http://127.0.0.1:{owner.server_port}"
        limited = f"http://127.0.0.1:{reader.server_port}"
        before = snapshot(store)
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"))
        stack.callback(browser.close)
        print(browser.version)
        errors = []

        def tab(**options):
            page = browser.new_page(**options)
            page.set_default_timeout(5000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda r: errors.append(r.url) if not r.url.startswith(
                (base + "/", limited + "/", "chrome-extension://", "chrome://resources/")) else None)
            return page

        page = tab()
        current = page.locator(".paper:visible .paper-copy")
        history = base + "/?filter=all&scope=history&arrival=topic"
        url = history
        page.goto(url)
        for width, height in [(1440, 1120), (375, 1800)]:
            page.set_viewport_size(dict(width=width, height=height))
            for theme in ("light", "dark"):
                page.locator("#theme").select_option(theme)
                check(page)
                assert current.get_attribute("id") == f"work-{shared}"
                assert current.locator(".path").inner_text().startswith("PubMed")
                assert current.locator(".abstract").is_visible()
                assert "人工修订" in current.inner_text()
                page.screenshot(path=output / f"{width}-{theme}.png")
            page.locator(".candidate a").last.click()
            assert current.get_attribute("id") == f"work-{private}"
            page.get_by_text("返回列表", exact=True).click()
            page.locator('[data-key="k"]').click()
            assert current.get_attribute("id") == f"work-{shared}"
        page.set_viewport_size(dict(width=1100, height=620))
        url += "&type=clinical&tag=clinical&tag=rct"
        page.goto(url)
        assert page.locator(".classification-tools :checked[type=checkbox]").count() == 2
        current.locator(".notes summary").click()
        current.locator("textarea").press("x")
        assert current.locator("textarea").input_value() == "x"
        page.locator(".reading").focus()
        page.keyboard.press("j")
        assert current.get_attribute("id") == f"work-{private}"
        page.keyboard.press("Space")
        page.keyboard.press("a")
        assert page.locator("#preview").is_visible()
        page.keyboard.press("Escape")
        page.locator(".candidate input").first.check()
        detail = page.locator(".reading")
        offset = detail.evaluate("el => {el.scrollTop = 75; return el.scrollTop}")
        assert offset > 0
        page.locator('.topics [data-topic="2"]').click()
        assert not page.locator(".candidate :checked").count()
        assert page.locator(f"#work-{shared}").locator("..").locator(".decision").inner_text() == "略过"
        page.locator('.topics [data-topic="1"]').click()
        assert page.url == url
        assert detail.evaluate("el => el.scrollTop") == offset
        page.reload()
        assert detail.evaluate("el => el.scrollTop") == offset
        assert current.get_attribute("id") == f"work-{private}"
        assert not page.locator(".candidate :checked").count()
        page.keyboard.press("k")
        assert current.get_attribute("id") == f"work-{shared}"
        page.keyboard.press("Control+k")
        page.locator("#commands input").fill("900000002")
        page.locator(".results a").click()
        assert "topic=2" in page.url and "900000002" in current.inner_text()
        page.goto(limited + "/?filter=included")
        page.keyboard.press("Meta+k")
        page.locator("#commands input").fill("900000002")
        page.get_by_text("未找到文献", exact=True).wait_for()
        assert "900000002" not in page.locator("body").inner_text()
        assert not page.locator("form[method=post]").count()
        page.locator("#commands > button").click()
        page.locator(".reading").focus()
        with page.expect_response("**/fulltext/*") as pdf:
            page.keyboard.press("p")
        assert pdf.value.status == 200
        assert page.request.post(base + "/batch", form={"topic": "1", "decision": "included"}).status == 403
        assert before == snapshot(store)

        check_resume(tab, store, history, private, shared)
        before = snapshot(store)

        # Independent tabs submit the same snapshot, then a newer decision invalidates undo.
        other = tab()
        pending = base + "/?filter=pending"
        for window in (page, other):
            window.goto(pending)
        page.evaluate("document.body.dispatchEvent(new KeyboardEvent('keydown', {key:'x', bubbles:true, isComposing:true}))")
        assert before == snapshot(store)
        with page.expect_navigation():
            page.keyboard.press("a")
        assert page.locator(".reading .empty").is_visible()
        with other.expect_navigation() as stale:
            other.keyboard.press("x")
        assert stale.value.status == 400 and other.locator(".notice.error").is_visible()
        other.locator(".scope-hint a").last.click()
        other.goto(base + "/?filter=included#work-" + str(private))
        with other.expect_navigation():
            other.keyboard.press("x")
        with page.expect_navigation() as expired:
            page.keyboard.press("z")
        assert expired.value.status == 400
        assert store.view("skipped")[2][0]["id"] == private
        with other.expect_navigation():
            other.keyboard.press("z")
        assert len(store.view("included")[2]) == 2
        page.goto(url)
        for box in page.locator(".candidate input").all():
            box.check()
        page.get_by_text("批量略过", exact=True).click()
        assert len(store.view("skipped")[2]) == 2
        for box in page.locator(".candidate input").all():
            box.check()
        page.get_by_text("批量收录", exact=True).click()
        assert len(store.view("included")[2]) == 2
        page.locator(".operations > div button").click()
        assert len(store.view("skipped")[2]) == 2
        # An earlier undo is stale even when the current decisions look the same.
        page.locator(".operations details summary").click()
        with page.expect_navigation() as repeat:
            page.locator(".operations details button").first.click()
        assert repeat.value.status == 400 and len(store.view("skipped")[2]) == 2
        assert store.for_topic(2).view("skipped")[2][0]["id"] == shared
        plain = tab(java_script_enabled=False)
        plain.goto(url)
        for box in plain.locator(".candidate input").all():
            box.check()
        plain.get_by_text("批量收录", exact=True).click()
        assert len(store.view("included")[2]) == 2
        assert plain.locator(".paper:visible").count() == 2
        plain.locator('form[action="/decision"] button[value=skipped]').first.click()
        assert len(store.view("skipped")[2]) == 1
        plain.locator(".operations > div button").click()
        assert len(store.view("included")[2]) == 2
        plain.locator(".notes summary").first.click()
        plain.locator(".notes textarea").first.fill("Synthetic note A")
        plain.locator(".notes button").first.click()
        assert "Synthetic note A" in plain.content()
        assert "Synthetic note A" not in plain.request.get(base + "/?topic=2").text()
        assert not errors, errors
        print("PASS")


if __name__ == "__main__":
    main()
