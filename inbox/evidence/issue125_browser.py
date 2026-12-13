"""Optional Playwright verification with a disposable offline inbox."""

import os
import re
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright

from inbox.__main__ import InboxServer
from inbox.store import Store
from inbox.test_inbox import Provider
from inbox.test_zotero import run_server
from inbox.worker import Worker, collect


def fixture(path):
    store = Store(path)
    shared = "900000003"
    for i, label in enumerate(("A", "B"), 1):
        topic = store.for_topic(i)
        version = topic.save(dict(name=f"课题 {label} · 文献阅读体验", query=f"fixture-{label}",
                                  scope="离线合成样本", criteria="核对题录与阅读决定",
                                  start="2025-01-01", end="2025-01-02"))
        source = Provider(2)
        source.ids = [shared, f"90000000{i}"]
        source.title_prefix = "Reading across collections · A synthetic comparison of " + "LongBibliographicTitle" * 4
        topic.enqueue("backfill")
        collect(store, source, store.claim())
        work = store.work_id(shared)
        topic.decide(work, "included" if i == 1 else "skipped")
        topic.revise_triage(work, version, "priority" if i == 1 else "background", "合成样本 · 双课题对照")
        # Prewarm the existing offline title cache before comparing all database rows.
        topic.refresh_triage(history=True)
    day = datetime.now(UTC).date()
    unique, topics = store.overview(day=day)
    assert unique == 3 and [t["new_count"] for t in topics] == [2, 2]
    assert all(not t["new_count"] for t in store.overview(day=day + timedelta(days=1))[1])
    return store


def snapshot(store):
    with store.connection() as db:
        return list(db.iterdump())


def check(page):
    assert page.locator(".overview :is(td,th)").evaluate_all(
        "cells => cells.every(cell => cell.scrollWidth <= cell.clientWidth + 1)")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), page.url
    assert page.locator("nav[aria-label=主导航]").is_visible()


def contrast(page):
    def luminance(color):
        rgb = [int(value) / 255 for value in re.findall(r"\d+", color)]
        linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in rgb]
        return sum(c * w for c, w in zip(linear, (.2126, .7152, .0722), strict=True))

    colors = page.evaluate("""() => [
        getComputedStyle(document.body).color,
        getComputedStyle(document.documentElement).backgroundColor,
        getComputedStyle(document.querySelector('.inbox')).backgroundColor
    ]""")
    ink, canvas, paper = map(luminance, colors)
    ratios = [(max(ink, bg) + .05) / (min(ink, bg) + .05) for bg in (canvas, paper)]
    assert min(ratios) >= 4.5
    return [round(r, 2) for r in ratios]


def visit(page, label):
    page.locator("nav[aria-label=主导航]").get_by_text(label, exact=True).click()
    check(page)


def main():
    output = Path(__file__).with_name("issue125")
    output.mkdir(exist_ok=True)
    with TemporaryDirectory() as directory, sync_playwright() as pw, ExitStack() as stack:
        path = Path(directory) / "fixture.sqlite3"
        store = fixture(path)
        before = snapshot(store)
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"))
        stack.callback(browser.close)
        print(browser.version)
        owner = InboxServer(0, store, Worker(store, Provider(), 0, offline=True))
        reader = InboxServer(0, Store(path, read_only=True), None, read_only_topic=1)
        for server in (owner, reader):
            stack.callback(run_server(server))
        base = f"http://127.0.0.1:{owner.server_port}"
        scoped = f"http://127.0.0.1:{reader.server_port}"
        page = browser.new_page(color_scheme="light", reduced_motion="reduce")
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda r: errors.append(r.url) if not r.url.startswith((base + "/", scoped + "/")) else None)
        picker = page.locator("#theme")
        for width, height in [(1440, 1120), (375, 1450), (320, 820)]:
            page.set_viewport_size(dict(width=width, height=height))
            page.goto(base + "/?filter=skipped&topic=2&scope=history&arrival=topic")
            check(page)
            assert page.locator(".decision.skipped").count() == 1
            if width == 1440:
                assert picker.input_value() == "system"
                page.emulate_media(color_scheme="dark")
                system_dark = contrast(page)
                page.emulate_media(color_scheme="light")
                assert system_dark != contrast(page)
                page.keyboard.press("Tab")
                assert page.evaluate("getComputedStyle(document.activeElement).outlineStyle") == "solid"
                page.locator(".brand").blur()
            for mode in ("light", "dark"):
                picker.select_option(mode)
                check(page)
                print(width, mode, contrast(page))
                assert (mode == "dark") == (contrast(page) == system_dark)
                if width != 320:
                    page.screenshot(path=output / f"{width}-{mode}.png")
            for label in ("相关推荐", "标准", "分析", "监测与配置", "收件箱"):
                visit(page, label)
                assert picker.input_value() == "dark"
                picker.select_option("light")
                picker.select_option("dark")
            assert page.url == base + "/?filter=skipped&topic=2&scope=history&arrival=topic"
            assert page.locator(".decision.skipped").count() == 1
            page.get_by_text("刷新", exact=True).first.click()
            assert page.locator(".decision.skipped").count() == 1
            page.goto(base + "/?filter=included&topic=2")
            assert page.locator(".empty").first.is_visible()
            check(page)
            page.locator('.topic-form input[name=name]').fill(" ")
            page.locator(".topic-form button").first.click()
            assert page.locator(".notice.error").is_visible()
            check(page)
            page.goto(scoped + "/?filter=included")
            assert page.locator(".decision.included").count() == 1
            for label in ("标准", "分析", "收件箱"):
                visit(page, label)
                assert "900000002" not in page.content()
                assert not page.locator('a[href^="/monitoring"],a[href^="/recommendations"],form[method=post]').count()
            assert page.url == scoped + "/?filter=included"
        filtered = "/?filter=skipped&topic=2&scope=history&arrival=topic&type=clinical&tag=clinical&tag=rct"
        page.goto(base + filtered)
        for label in ("相关推荐", "标准", "分析", "监测与配置", "收件箱"):
            visit(page, label)
        assert page.url == base + filtered
        assert page.locator(".classification-tags :checked").count() == 2
        assert page.request.post(scoped + "/decision").status == 403
        assert page.request.get(scoped + "/analysis?topic=2").status == 404
        for js in (False, True):
            fallback = browser.new_page(java_script_enabled=js, color_scheme="dark")
            fallback.add_init_script("Object.defineProperty(window,'localStorage',{get(){throw Error()}})")
            fallback.goto(base + "/?topic=2&filter=skipped")
            assert fallback.locator("#theme").is_visible() == js
            assert contrast(fallback) == system_dark
            if js:
                fallback.locator("#theme").select_option("light")
                assert contrast(fallback) != system_dark
            visit(fallback, "分析")
            visit(fallback, "收件箱")
            assert fallback.locator(".decision.skipped").count() == 1
            fallback.locator(".classification-tools summary").click()
            fallback.get_by_text("应用筛选", exact=True).click()
            assert fallback.locator(".decision.skipped").count() == 1
        assert not errors, errors
        assert before == snapshot(store)
        print("PASS")


if __name__ == "__main__":
    main()
