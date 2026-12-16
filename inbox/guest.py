"""Build the self-contained guest subscription centre from synthetic snapshots."""
import argparse
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory

from .evidence.issue145_trial import QUERIES, change, fixture
from .subscriptions import snapshot
from .subscriptions_web import _receipt, _results, _row

ROOT = Path(__file__).parent


def receipt_detail(row, receipt):
    if receipt["state"] == "failed":
        result = "此次未成功，未替换上次成功结果。"
    else:
        # Show source labels without linking the receipt back to itself.
        items = []
        for item in row["items"]:
            sources = [dict(source, url=None) for source in item["sources"]]
            items.append(dict(item, sources=sources))
        result = _results(dict(row, items=items))
    return (f'<template id="{receipt["url"][1:]}"><h2>{escape(row["name"])}</h2>'
            f'<p>{_receipt(dict(receipt, url=None))}</p>{result}</template>')


def templates(directory):
    # Query changes have no collection step. Only the presence of the original
    # results for each topic matters, so pre-render all four coverage cases.
    for mask in range(4):
        store = fixture(directory / f"{mask}.db")
        for tid in (1, 2):
            if mask & tid:
                change(store, f"/query/{tid}", dict(query=QUERIES[1], version=str(tid)))
        model = snapshot(store)
        links = {}
        for row in model["rows"]:
            key = row["kind"] + str(row["topic_id"])
            for field in ("last_success", "latest_attempt"):
                receipt = row[field]
                if not receipt:
                    continue
                # Replace wall-clock timestamps and internal paths before rendering.
                failed = receipt["state"] == "failed"
                stamp = "2025-01-04" if failed else "2025-01-03"
                receipt.update(started_at=stamp + " 09:00", finished_at=stamp + " 09:02")
                target = f'#{key}-{receipt["id"]}'
                links[receipt["url"]] = target
                receipt["url"] = target
                if not mask and (field == "last_success" or failed):
                    yield receipt_detail(row, receipt)
        for group in [model, *model["rows"]]:
            for item in group["items"]:
                for source in item["sources"]:
                    source["url"] = links[source["url"]]
        for journals in (0, 1):
            total = dict(model, new_count=None) if journals else model
            yield f'<template id="total-{mask}-{journals}">{_results(total, total=True)}</template>'
        if mask in (0, 3):
            for row in model["rows"]:
                key = row["kind"] + str(row["topic_id"])
                for enabled in ([True, False] if row["kind"] == "seed" else [True]):
                    card = _row(dict(row, enabled=enabled, version=None), None)
                    yield f'<template id="{key}-{int(bool(mask))}-{int(enabled)}">{card}</template>'
    for enabled in (True, False):
        card = _row(dict(kind="journal", name="合成期刊", enabled=enabled,
                         status="never_run", new_count=None), None)
        yield f'<template id="journal-{int(enabled)}">{card}</template>'


def build(output):
    with TemporaryDirectory() as directory:
        cards = "\n".join(templates(Path(directory)))
    options = "".join(f"<option>{escape(q)}</option>" for q in QUERIES)
    html = f"""<!doctype html>
<html lang="zh-Hans"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self';
 style-src 'self'; form-action 'none'; base-uri 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>订阅中心 · Research Radar 合成体验</title>
<link rel="stylesheet" href="style.css"><script src="theme.js"></script>
<script defer src="guest.js"></script></head>
<body><header class="masthead"><div class="masthead-inner">
<strong class="brand">Research Radar</strong><nav><a href="#" aria-current="page">订阅中心</a></nav>
<label hidden>主题 <select id="theme"><option value="system">跟随系统</option>
<option value="light">浅色</option><option value="dark">深色</option></select></label>
</div></header>
<main class="shell subscriptions">
<div class="panel-heading"><h1>订阅中心</h1><button id="reset">重置样例</button></div>
<aside role="note" class="notice"><strong>合成体验 · 模拟更新</strong>　
仅保存在当前浏览器，无真实采集或订阅写入。请勿填写真实资料。时间均为 UTC。</aside>
<noscript>请启用 JavaScript 以操作合成样例。</noscript>
<p id="storage" class="error" role="alert"></p><p role="status"></p>
<section id="detail" hidden tabindex="-1"></section>
<section id="guest-search">
  <div class="panel-heading"><h2>课题回溯 · 合成题录</h2>
    <button class="primary" id="create-topic">新建课题</button></div>
  <div id="saved-topics"></div>
  <div id="editor" hidden>
    <p class="muted" id="search-help">只查本地虚构题名，忽略大小写，空格分隔的词须全部匹配。试试 FMT 或 随访。
      按模拟 PubMed 建档日（crdt，含首尾）筛选，发表年另列。请勿填写真实资料。</p>
    <form autocomplete="off" novalidate aria-describedby="search-help">
      <label>课题名称<input id="topic-name" required maxlength="120" placeholder="菌群移植文献练习"></label>
      <label>检索词<input id="topic-query" required maxlength="300" placeholder="FMT"></label>
      <label>建档起日<input type="date" required id="topic-start" value="2025-01-01"></label>
      <label>建档止日<input type="date" required id="topic-end" value="2025-01-03"></label>
      <button class="primary">立即搜索</button>
      <button type="button" id="save-topic">保存课题</button>
    </form>
    <p class="muted">一次性回溯，不开启订阅。保存后自动记录每轮搜索，修改条件后请再点保存课题。未保存的草稿在刷新后清除。</p>
    <p id="search-state" aria-live="polite"></p>
    <div id="round"></div>
    <div id="collection"></div>
  </div>
</section>
<section><h2>各订阅最近成功的结果</h2><div id="total"></div>
<p class="muted">展开明细，点击来源查看模拟回执。存在未检查的订阅时，总数未知，仅列出已知结果。</p></section>
<section><h2>主题检索 · 2</h2><div id="topics"></div></section>
<section><h2>关键论文跟踪 · 1</h2><div id="tracking"></div></section>
<section><h2>期刊订阅 · <span id="count"></span></h2>
<details id="register"><summary>登记期刊</summary>
<form autocomplete="off">
<label>期刊名称<input name="name" required maxlength="200"></label>
<label>ISSN（如 1234-5679）<input name="issn" required maxlength="9"></label>
<label>起始日期（UTC）<input type="date" name="start" required></label>
<button class="primary">登记期刊</button></form><p class="error" role="alert"></p></details>
<div id="journals"></div></section>
<template id="query"><form class="panel-heading">
<label>合成检索式 <strong aria-live="polite"></strong><select>{options}</select></label>
<span class="muted"></span>
<button>保存检索</button></form></template>
{cards}
</main></body></html>
"""
    _write(output, html, "guest_demo.js")


def build_live(output):
    """Build the four assets for the same-origin PubMed application."""
    html = """<!doctype html>
<html lang="zh-Hans"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self';
 style-src 'self'; connect-src 'self'; form-action 'none'; base-uri 'none'">
<meta name="referrer" content="no-referrer">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PubMed 实查 · Research Radar</title>
<link rel="stylesheet" href="style.css"><script src="theme.js"></script>
<script defer src="guest.js"></script></head>
<body class="guest-live"><header class="masthead"><div class="masthead-inner">
<strong class="brand">Research Radar</strong>
<label hidden>主题 <select id="theme"><option value="system">跟随系统</option>
<option value="light">浅色</option><option value="dark">深色</option></select></label>
</div></header>
<main class="shell subscriptions">
<div class="panel-heading"><h1>PubMed 公开题录实查</h1><button id="reset">重置本机课题</button></div>
<aside role="note" class="notice"><strong>一次性检索 · 无需登录</strong>　
检索式和日期将通过本站发往 PubMed，请勿输入私人或临床资料。每次最多取回 50 条，不开启订阅。
保存的课题和检索记录留在当前浏览器。仅在你开启同步并确认检索后，本站才向 Zotero 发送实取题录。</aside>
<noscript>请启用 JavaScript 以检索题录。</noscript>
<p id="storage" class="error" role="alert"></p><p role="status"></p>
<section id="guest-search">
  <div class="panel-heading"><h2>课题回溯</h2>
    <button class="primary" id="create-topic">新建课题</button></div>
  <div id="saved-topics"></div>
  <div id="editor" hidden>
    <details id="z-settings" hidden>
      <summary>我的 Zotero · 连接与待筛分类</summary>
      <p>请在新窗口授权本人的个人文库，返回后核验。同步批次的实取题录在本站加密保留至连接到期（最长 24 小时），用于回查和重试。断开将删除本站连接和回执，远端撤权请到 Zotero。共用设备上还请清除本机记录。</p>
      <p id="z-status" role="status"></p>
      <div class="draft-actions">
        <button id="z-connect">连接 Zotero</button>
        <button id="z-refresh">核验连接</button>
        <button id="z-disconnect" hidden>断开连接</button>
      </div>
      <div id="z-options" hidden>
        <label>本课题的待筛分类<select id="z-choice"></select></label>
        <label id="z-new">新分类别名（最多 32 字，仅文字、数字、空格、下划线或短横线，请勿填写私人课题名）<input id="z-alias" maxlength="32" autocomplete="off" spellcheck="false"></label>
        <div class="draft-actions">
          <button id="z-enable">应用分类并开启同步</button>
          <button id="z-disable">停用同步</button>
        </div>
      </div>
    </details>
    <form autocomplete="off" novalidate>
      <label for="topic-name">你想研究什么？（用作课题名称，可改）</label>
      <input id="topic-name" spellcheck="false" aria-describedby="topic-help" placeholder="输入课题或研究问题">
      <p class="muted" id="topic-help">点击生成或重新生成时，仅将当前研究问题发送给本站服务器上的检索智能体。请勿填写私密或患者信息。规则辅助和手写仅在本机处理。只有明确确认检索才发送检索式和日期。</p>
      <div class="draft-actions">
        <button type="button" id="generate" aria-describedby="topic-help">智能体生成检索式</button>
        <button type="button" id="cancel-generation" hidden>取消生成</button>
        <button type="button" id="rules">本机规则辅助</button>
        <button type="button" id="manual">手动编写</button>
      </div>
      <p id="generation-status" aria-live="polite"></p>
      <p id="draft-note" role="alert"></p>
      <div id="suggestions" tabindex="-1" role="region" aria-label="核对建议" hidden></div>
      <div id="review" hidden>
        <label>检索式（可编辑）<textarea id="topic-query" rows="4" required spellcheck="false"
          aria-describedby="query-help query-count"></textarea></label>
        <button type="button" id="undo-query" hidden>撤销替换</button>
        <p id="query-help">保存和检索时去掉首尾空白，换行转为空格。请核对实际检索式。</p>
        <strong id="query-count" aria-live="polite"></strong>
        <div id="query-preview"></div>
        <strong id="date-preview" aria-live="polite"></strong>
        <div class="draft-actions">
          <button type="button" id="date-recent">近 2 年</button>
          <button type="button" id="date-all">不限日期</button>
        </div>
        <p class="muted" id="search-help">按本地日历计算，含首尾。可直接修改起止日，全部留空表示不限。建档日（crdt）与发表年不同。历史回溯或荟萃检索请核对覆盖范围，每轮最多取 50 条。</p>
        <label>建档起日<input type="date" id="topic-start"></label>
        <label>建档止日<input type="date" id="topic-end"></label>
        <div id="z-plan" hidden>
          <p id="z-target" aria-live="polite"></p>
          <label class="check" hidden><input type="checkbox" id="z-only">仅检索，不写入 Zotero</label>
        </div>
        <p id="send-scope">确认后仅将上方预览式和建档日期经本站发送至 PubMed，不另发课题名。单独保存仅写入本机。</p>
        <button type="button" id="save-search" aria-describedby="query-preview date-preview z-target send-scope">保存课题并确认检索 PubMed</button>
        <button type="button" id="save-topic">保存课题</button>
        <button type="button" class="primary" aria-describedby="query-preview date-preview z-target send-scope">确认检索 PubMed</button>
      </div>
    </form>
    <p class="muted">新课题只查一次不会保存。已保存课题自动记录每轮检索。修改条件后请再点保存课题，刷新会清除未保存的草稿。</p>
    <p id="search-state" aria-live="polite"></p>
    <div id="z-receipt" aria-live="polite"></div>
    <div id="collection"><div id="round"></div></div>
  </div>
</section>
</main></body></html>
"""
    _write(output, html, "guest_live.js")


def _write(output, html, adapter):
    output.mkdir(parents=True)
    (output / "index.html").write_text(html, encoding="utf-8")
    for asset in ("style.css", "theme.js"):
        (output / asset).write_bytes((ROOT / asset).read_bytes())
    scripts = [adapter]
    if adapter == "guest_live.js":
        scripts.append("guest_suggest.js")
    scripts.append("guest.js")
    (output / "guest.js").write_bytes(b"\n".join((ROOT / name).read_bytes() for name in scripts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New directory for public assets only")
    parser.add_argument("--live", action="store_true", help="Build the same-origin PubMed page")
    args = parser.parse_args()
    (build_live if args.live else build)(args.output)
