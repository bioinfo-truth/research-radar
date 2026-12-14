"""Exercise only the disposable loopback M14 server in headless Chromium."""
import os
from contextlib import ExitStack

from playwright.sync_api import expect, sync_playwright

from inbox.evidence.issue125_browser import check
from inbox.evidence.issue145_trial import trial
from inbox.test_zotero import run_server


def exercise(browser, width, scheme):
    page = browser.new_page(viewport=dict(width=width, height=900), color_scheme=scheme)
    page.set_default_timeout(4000)
    external = []
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("response", lambda r: errors.append(r.status)
            if r.request.method == "GET" and r.status >= 400 else None)
    page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/")
               else external.append(route.request.resource_type) or route.abort())
    with trial() as server, ExitStack() as stack:
        stack.callback(run_server(server))
        base = "http://" + server.authority
        page.goto(base + "/")
        page.locator("#theme").select_option(scheme)
        check(page)
        page.get_by_text("进入订阅中心").click()
        check(page)
        expect(page.get_by_role("note")).to_contain_text("离线合成")
        expect(page.locator("body")).to_contain_text("最近成功新增 0 篇")
        expect(page.locator("body")).to_contain_text("排期未知")
        total = page.locator("main section").first
        total.get_by_text("去重新增 3 篇", exact=False).click()
        shared = total.locator("li").filter(has_text="900000003")
        expect(shared.locator("a")).to_have_count(2)
        shared.locator("a").last.click()
        check(page)
        expect(page.locator("h2")).to_have_text("合成课题 B")
        page.get_by_text("返回订阅中心").click()
        page.locator("article a").filter(has_text="失败").first.click()
        expect(page.locator("body")).to_contain_text("此次未成功")
        page.get_by_text("返回订阅中心").click()

        page.get_by_text("调整检索").first.click()
        check(page)
        old = page.locator('form[action="/query/1"]').evaluate(
            "form => Object.fromEntries(new FormData(form))")
        page.get_by_label("合成检索式").select_option(index=1)
        page.get_by_text("保存检索").click()
        expect(page.get_by_text("管理跟踪")).to_be_visible()
        page.reload()
        for path, code in (("/query/1", 400), ("/topic", 403)):
            assert page.evaluate("""async ([path, data]) => (await fetch(path, {
                method:'POST', body:new URLSearchParams(data)})).status""", [path, old]) == code
        seed = page.get_by_role("article", name="合成关键论文 A")
        for button, state in (("暂停跟踪", "已暂停"), ("开启跟踪", "已开启")):
            seed.get_by_text("管理跟踪").click()
            expect(page.get_by_label("合成检索式")).to_have_value("fixture AND comparison")
            page.get_by_text(button).click()
            expect(seed).to_contain_text(state)
            page.reload()
            expect(seed).to_contain_text(state)

        def register(issn, name="演练期刊"):
            page.locator('[name="name"]').fill(name)
            page.locator('[name="issn"]').fill(issn)
            page.locator('[name="start"]').fill("2025-01-01")
            check(page)
            page.get_by_role("button", name="登记期刊").click()

        page.locator("summary").filter(has_text="登记期刊").click()
        register("1234-5678")
        expect(page.get_by_role("alert")).to_contain_text("校验位")
        register("1234-5679")
        page.locator("summary").filter(has_text="登记期刊").click()
        register("12345679")
        expect(page.get_by_role("alert")).to_contain_text("已登记")
        journal = page.get_by_role("article", name="演练期刊")
        expect(journal).to_have_count(1)
        register("2434-561X", "第二本期刊")
        expect(page.get_by_role("article", name="第二本期刊")).to_have_count(1)
        for action, state in (("暂停", "已暂停"), ("恢复", "已开启")):
            journal.get_by_role("button", name=action + " 演练期刊").click()
            expect(journal).to_contain_text(state)
            page.reload()
            expect(journal).to_contain_text(state)
            expect(page.locator("#theme")).to_have_value(scheme)
            check(page)
        port = server.server_port
    with trial(port) as reset, ExitStack() as stack:
        stack.callback(run_server(reset))
        page.reload()
        expect(journal).to_have_count(0)
        expect(page.locator("body")).to_contain_text("去重新增 3 篇")
        assert page.request.post(base + "/query/1", form=old, headers={"Origin": base}).status == 403
    assert not errors, errors
    assert not external, external
    page.close()
    print(width, scheme, "PASS")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ["CHROMIUM"])
        print(browser.version)
        for width in (1360, 375):
            for scheme in ("light", "dark"):
                exercise(browser, width, scheme)
        browser.close()
