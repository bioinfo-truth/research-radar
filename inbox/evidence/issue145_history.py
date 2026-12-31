"""Real browser history checks, without request interception. Use full Chrome."""
import os
from contextlib import ExitStack

from playwright.sync_api import expect, sync_playwright

from inbox.evidence.issue145_trial import trial
from inbox.test_issue145 import dump
from inbox.test_zotero import run_server

# Observe the restored DOM before the application receives pageshow. A later
# correct render alone would miss stale content flashing on screen.
PROBE = """
addEventListener("pageshow", event => {
  window.wasCached = event.persisted;
  if (event.persisted && document.querySelector("main, form, #trial-content > *"))
    sessionStorage.setItem("stale", "yes");
}, true);
"""


def exercise(browser, cached, width, scheme):
    page = browser.new_page(viewport=dict(width=width, height=900), color_scheme=scheme)
    page.add_init_script(PROBE)
    page.set_default_timeout(5000)
    reads = []
    restored_paths = set()
    page.on("request", lambda r: reads.append((r.url, r.resource_type)) if r.method == "GET" else None)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def travel(path, forward=False):
        reads.clear()
        navigate = page.go_forward if forward else page.go_back
        navigate(wait_until="commit")
        page.wait_for_url(base + path, wait_until="commit")
        page.wait_for_function("window.wasCached !== undefined")
        restored = page.evaluate("window.wasCached")
        assert not page.evaluate("sessionStorage.getItem('stale')")
        if restored:
            assert cached
            restored_paths.add(path)
        page.wait_for_function("""document.querySelector("main") ||
            document.querySelector("#trial-retry").innerText.includes("失效")""")
        assert (base + path, "fetch" if restored else "document") in reads, reads

    def rejected(server, path, form, code):
        before = dump(server)
        response = page.request.post(base + path, form=form, headers={"Origin": base})
        assert response.status == code, response.status
        assert dump(server) == before

    def fields(selector):
        return page.locator(selector).evaluate("f => Object.fromEntries(new FormData(f))")

    center = "/subscriptions"
    settings = "/settings/1"
    with trial() as server, ExitStack() as stack:
        stack.callback(run_server(server))
        port = server.server_port
        base = "http://" + server.authority
        page.goto(base + "/")
        page.get_by_text("进入订阅中心").click()
        page.get_by_text("管理跟踪").click()
        tracking = fields('form[action="/tracking/1"]') | {"enabled": "0"}
        page.get_by_text("暂停跟踪").click()
        expect(page.get_by_role("article", name="合成关键论文 A")).to_contain_text("已暂停")
        travel(settings)
        expect(page.get_by_text("开启跟踪")).to_be_visible()
        assert not server.store.seeds()[0]["tracking"]
        rejected(server, "/tracking/1", tracking, 400)
        page.reload()
        expect(page.get_by_text("开启跟踪")).to_be_visible()
        page.get_by_text("返回订阅中心").click()

        page.locator("summary").filter(has_text="登记期刊").click()
        page.locator('[name="name"]').fill("旧期刊")
        page.locator('[name="issn"]').fill("1234-5679")
        page.locator('[name="start"]').fill("2025-01-01")
        page.get_by_role("button", name="登记期刊").click()
        page.get_by_text("管理跟踪").click()
        page.get_by_text("返回订阅中心").click()
        journal = fields('article form[action="/subscriptions/journal"]')
        page.get_by_role("button", name="暂停 旧期刊").click()
        expect(page.get_by_role("button", name="恢复 旧期刊")).to_be_visible()
        for path in (center, settings, center):
            travel(path)
        expect(page.get_by_role("button", name="恢复 旧期刊")).to_be_visible()
        rejected(server, "/subscriptions/journal", journal, 400)
        page.reload()
        expect(page.get_by_role("button", name="恢复 旧期刊")).to_be_visible()

        total = page.locator("main section").first
        total.locator("summary").click()
        total.locator("li").filter(has_text="900000001").locator("a").click()
        expect(page.get_by_text("合成回执")).to_be_visible()
        receipt = page.url.removeprefix(base)
        page.get_by_text("返回订阅中心").click()
        page.get_by_text("调整检索").first.click()
        page.get_by_label("合成检索式").select_option(index=1)
        page.get_by_text("保存检索").click()
        expect(page.get_by_text("管理跟踪")).to_be_visible()
        for path in (settings, center, receipt):
            travel(path)
        expect(page.locator("body")).to_contain_text("失效")
        expect(page.locator("body")).not_to_contain_text("900000001")
        travel(center)
        travel(receipt, forward=True)
        expect(page.locator("body")).to_contain_text("失效")
        expect(page.locator("body")).not_to_contain_text("900000001")
        assert page.request.get(base + receipt).status == 404
        page.goto(base + center)
        page.get_by_text("管理跟踪").click()
        expect(page.get_by_label("合成检索式")).to_have_value("fixture AND comparison")

    with trial(port) as reset, ExitStack() as stack:
        stack.callback(run_server(reset))
        travel(center)
        expect(page.locator("body")).not_to_contain_text("旧期刊")
        expect(page.locator("body")).to_contain_text("去重新增 3 篇")
        assert page.request.get(base + receipt).status == 404
        rejected(reset, "/subscriptions/journal", journal, 403)
        travel(settings, forward=True)
        expect(page.get_by_label("合成检索式")).to_have_value("fixture")
        expect(page.get_by_text("暂停跟踪")).to_be_visible()
        if cached:
            assert restored_paths == {settings, center, receipt}, restored_paths
            # A second visit can evict a no-store entry. Start with a fresh one.
            page.goto(base + center)
            page.get_by_text("管理跟踪").click()
            page.context.set_offline(True)
            travel(center)
            expect(page.locator("form, main")).to_have_count(0)
            page.context.set_offline(False)
            page.get_by_text("重试", exact=True).click()
            expect(page.locator("body")).to_contain_text("去重新增 3 篇")
        assert not errors, errors
        page.close()
    print(width, scheme, "BFCache", cached, "PASS")


if __name__ == "__main__":
    with sync_playwright() as pw:
        for cached in (True, False):
            browser = pw.chromium.launch(
                executable_path=os.environ["CHROMIUM"],
                args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
                ignore_default_args=["--disable-back-forward-cache"] if cached else [],
            )
            print(browser.version)
            for width in (1360, 375):
                for scheme in ("light", "dark"):
                    exercise(browser, cached, width, scheme)
            browser.close()
