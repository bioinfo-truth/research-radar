"""Run the synthetic trial through Chromium without a remote gateway."""
import os
from contextlib import ExitStack
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from inbox.evidence.issue125_browser import check
from inbox.evidence.issue139_trial import trial
from inbox.test_zotero import run_server


def exercise(browser, server, width, scheme):
    shared = server.store.work_id("900000003")
    page = browser.new_page(viewport=dict(width=width, height=900), color_scheme=scheme)
    page.set_default_timeout(5000)
    base = "http://" + server.authority
    failures = []
    page.on("response", lambda r: failures.append(r.status) if r.status >= 400 else None)
    page.on("requestfailed", lambda r: failures.append(r.resource_type))
    page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/")
               else route.abort())
    page.goto(base + "/today")
    page.locator("#theme").select_option(scheme)
    check(page)
    page.locator('a.metric[href*="group=citation"]').click()
    page.wait_for_url("**/today?*#results")
    page.locator(".choices a").click()
    # The citation group already previews the same six entries before selection.
    page.wait_for_url("**/today?*#evidence")
    expect(page.locator("#evidence li")).to_have_count(6)
    origin = parse_qs(urlsplit(page.url).query)
    page.locator("#evidence a").click()
    page.wait_for_url(f"**/?*#work-{shared}")
    check(page)
    assert page.locator(".paper:visible .paper-copy").get_attribute("id") == f"work-{shared}"
    for key, expected in (("x", "skipped"), ("z", "included")):
        with page.expect_navigation() as nav:
            page.keyboard.press(key)
        assert nav.value.status == 200, nav.value.status
        page.reload()
        assert page.locator("#theme").input_value() == scheme
        with server.store.connection() as db:
            assert dict(db.execute("SELECT topic_id,decision FROM topic_work WHERE work_id=?",
                                   (shared,))) == {1: expected, 2: "skipped"}
    page.get_by_text("返回今日发现", exact=True).click()
    page.wait_for_url("**/today?*#results")
    params = parse_qs(urlsplit(page.url).query)
    assert all(params[k] == origin[k] for k in ("day", "group", "work"))
    assert page.locator(".choices a[aria-current]").inner_text().startswith(f"#{shared} ")
    assert not failures, failures
    page.close()
    print(width, scheme, "PASS")


if __name__ == "__main__":
    with trial() as server, sync_playwright() as pw, ExitStack() as stack:
        stack.callback(run_server(server))
        browser = pw.chromium.launch(executable_path=os.environ["CHROMIUM"])
        stack.callback(browser.close)
        print(browser.version)
        for width in (1360, 375):
            for scheme in ("light", "dark"):
                exercise(browser, server, width, scheme)
