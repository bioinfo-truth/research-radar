// python3 -m inbox.guest --live OUT && node inbox/evidence/guest_live_browser.cjs OUT
// No listener or upstream. All requests are intercepted in an empty browser context.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");
const directory = process.argv[2];
const integrated = directory === "--server";
const root = integrated ? process.argv[3] : "https://guest.invalid/";
if (integrated) assert.match(root, /^http:\/\/127\.0\.0\.1:\d+\/$/);
const files = ["guest.js", "index.html", "style.css", "theme.js"];
if (!integrated) assert.deepEqual(fs.readdirSync(directory).sort(), files);
if (!integrated) assert.doesNotMatch(fs.readFileSync(path.join(directory, "guest.js"), "utf8"), /900111001|合成期刊/);
const errors = [];
const records = ["=甲<img>", "乙", "丙"].map((title, i) => ({
  pmid: String(900111001 + i), title, year: "2025", authors: i ? "" : "练习作者",
  journal: "虚构期刊", doi: i ? "" : "10.1234/test"
}));
const result = (items, state = "complete", hit_count = items.length, limit = 50) =>
  ({source: "PubMed", state, reason: "", hit_count, fetched_count: items.length, limit, items});
const first = '=甲,"一"';
const responses = new Map([
  [first, result(records.slice(0, 2))], ["二", result(records.slice(1))],
  ["空", result([])], ["截断", result(records.slice(0, 2), "truncated", 5, 2)],
  ["部分", result([records[1]], "partial", null)],
  ["无效", {status: 400}], ["限流", {status: 429}], ["异常", {status: 502}],
  ["超时", {status: 504}], ["缺失", {}], ["坏标识", result([{...records[0], pmid: "../"}])]
]);

async function open(browser, width, colorScheme) {
  const context = await browser.newContext({viewport: {width, height: 800}, colorScheme,
    acceptDownloads: true, serviceWorkers: "block"});
  const page = await context.newPage();
  page.setDefaultTimeout(4000);
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", m => {
    if (m.type() === "error" && !m.text().startsWith("Failed to load resource")) errors.push(m.text());
  });
  page.on("dialog", dialog => dialog.accept());
  const requests = [];
  let release;
  const delayed = new Promise(resolve => { release = resolve; });
  if (integrated) {
    page.on("request", req => {
      if (!req.url().startsWith(root)) errors.push("unexpected destination");
      if (req.method() === "POST") {
        assert.equal(req.url(), root + "api/pubmed/search");
        requests.push(req.postDataJSON());
      }
    });
  } else await page.context().route("**/*", async route => {
    const req = route.request();
    const file = files.find(name => req.url() === root + name);
    if (file && req.method() === "GET") return route.fulfill({path: path.join(directory, file)});
    if (req.method() !== "POST" || req.url() !== root + "api/pubmed/search" ||
        await req.headerValue("cookie") || await req.headerValue("authorization")) {
      errors.push("unexpected request");
      return route.abort();
    }
    const input = req.postDataJSON();
    requests.push(input);
    if (input.query === "延迟") {
      await delayed;
      return route.fulfill({json: result([records[0]])});
    }
    const value = responses.get(input.query);
    if (!value) return route.abort();
    if (value.status) return route.fulfill({status: value.status,
      json: {...result([], "failed", null), reason: "test_error"}});
    return route.fulfill({json: value});
  });
  await page.goto(root + "index.html");
  assert.equal(requests.length, 0);
  assert.equal(await page.locator("#saved-topics button").count(), 0);
  assert.equal(await page.evaluate(() => matchMedia("(prefers-color-scheme: dark)").matches), colorScheme === "dark");
  return {page, requests, release: () => release()};
}

async function csv(container, label) {
  const [download] = await Promise.all([container.page().waitForEvent("download"),
    container.getByRole("button", {name: "下载" + label + " CSV"}).click()]);
  assert.equal(download.suggestedFilename(), "PubMed-" + label + ".csv");
  const [header, ...lines] = fs.readFileSync(await download.path(), "utf8").slice(1).split("\r\n");
  return lines.map(line => {
    const values = [...line.matchAll(/"((?:[^"]|"")*)"(?:,|$)/g)].map(m => m[1].replaceAll('""', '"'));
    assert.equal(values.length, header.split(",").length);
    return Object.fromEntries(header.split(",").map((key, i) => [key, values[i]]));
  });
}

async function exercise({page, requests}) {
  const submit = "#editor .primary";
  const search = async (query, pattern) => {
    await page.fill("#topic-query", query);
    await page.click(submit);
    await page.locator("#search-state").filter({hasText: pattern}).waitFor();
  };
  await page.focus("#create-topic");
  await page.keyboard.press("Enter");
  assert.equal(await page.evaluate(() => document.activeElement.id), "topic-name");
  await page.fill("#topic-name", "本地课题");
  await search(first, /命中 2 · 实取 2 条 · 待筛 2 篇/);
  assert.deepEqual(requests, [{query: first, start: "", end: ""}]);
  assert.equal(await page.locator("#round img").count(), 0);
  assert.equal(await page.locator("#round a").first().getAttribute("href"), "https://pubmed.ncbi.nlm.nih.gov/900111001/");
  assert.match(await page.innerText("#round"), /练习作者 · 虚构期刊 · 2025 · DOI 10.1234/);
  await page.click("#save-topic");
  await page.fill("#topic-start", "2025-01-01");
  await search("二", /同时填写/);
  assert.equal(requests.length, 1);
  await page.fill("#topic-end", "2025-01-03");
  await search("二", /实取 2/);
  assert.deepEqual(requests[1], {query: "二", start: "2025-01-01", end: "2025-01-03"});
  assert.match(await page.innerText("#collection"), /累计命中 4 · 实取 4 条 · 唯一待筛 3 篇/);
  const all = page.locator("#collection > .exports");
  const log = await csv(all, "检索记录");
  assert.deepEqual(log.map(x => x.version), ["1", "2"]);
  assert.equal(log[0].query, "'" + first);
  assert.equal(log[0].start, "");
  assert.equal(log[1].end, "2025-01-03");
  for (const row of log) {
    assert.equal(row.date_basis, "crdt");
    assert.match(row.executed_at, /T.*Z$/);
    assert.equal(row.source, "PubMed");
    assert.equal(row.state, "complete");
    assert.equal(row.hit_count, "2");
    assert.equal(row.fetched_count, "2");
  }
  const works = await csv(all, "待筛题录");
  assert.deepEqual(works.map(x => x.pmid), records.map(x => x.pmid));
  assert.equal(works[0].title, "'=甲<img>");
  assert.equal(works[1].batch_ids, log.map(row => row.batch_id).join("|"));
  const latest = page.locator("#collection details").first();
  await latest.locator("summary").click();
  assert.deepEqual(await csv(latest, "检索记录"), [log[1]]);
  assert.deepEqual((await csv(latest, "待筛题录")).map(x => x.batch_ids), [log[1].batch_id, log[1].batch_id]);
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.reload();
  await page.click("#saved-topics button");
  assert.equal(await page.inputValue("#topic-query"), first);
  assert.equal(await page.locator("#collection details").count(), 2);
  for (const [query, pattern] of [["空", /无结果/], ["截断", /已截断/], ["部分", integrated ? /部分完成.*命中 2 · 实取 1/ : /部分完成.*命中 未知/],
    ["限流", /限流/], ["异常", /上游服务异常/], ["无效", /输入无效/], ["超时", /超时/],
    ["缺失", /响应缺失/], ["坏标识", /响应缺失/]]) {
    if (integrated && query === "无效") continue;
    await search(query, pattern);
  }
  assert.equal(await page.locator("#round a").count(), 0);
  assert.equal((await csv(all, "待筛题录")).length, integrated ? 50 : 3);
  const history = await csv(all, "检索记录");
  assert.deepEqual(history.slice(2, 5).map(x => x.state), ["complete", "truncated", "partial"]);
  assert.equal(history.length, integrated ? 10 : 11);
  assert(history.slice(5).every(x => x.state === "failed" && x.hit_count === (integrated && x.query === "坏标识" ? "1" : "") && x.fetched_count === "0"));
  if (integrated) {
    assert.equal(history[3].hit_count, "51");
    assert.equal(history[3].fetched_count, "50");
    assert.deepEqual(history.slice(5).map(row => row.reason),
      ["rate_limited", "upstream_error", "timeout", "missing_response", "missing_response"]);
  }
  assert.equal(page.url(), root + "index.html");
  assert.deepEqual(errors, []);
}

async function checkBoundaries(browser) {
  const {page, requests} = await open(browser, 360, "light");
  const sibling = await page.context().newPage();
  await sibling.goto(root);
  await page.click("#create-topic");
  await page.fill("#topic-name", "保留草稿");
  const query = page.locator("#topic-query");
  const submit = page.locator("#editor .primary");
  const state = page.locator("#search-state");
  const exact = "甲".repeat(299) + "𠮷";
  for (const text of ["abc OR ".repeat(42) + "abcdef NOT xyz", exact + "乙"]) {
    await query.fill("");
    await query.focus();
    await page.keyboard.insertText(text);
    assert.equal(await query.inputValue(), text);
    await page.click("#save-topic");
    assert.match(await state.innerText(), /超过 300 字/);
    await submit.click();
    assert.match(await state.innerText(), /超过 300 字/);
    assert.equal(await page.locator("#collection details").count(), 0);
    assert.equal(await page.evaluate(() => localStorage.getItem(storageKey)), null);
    assert.deepEqual(requests, []);
  }

  await sibling.click("#create-topic");
  await sibling.fill("#topic-name", "另一课题");
  await sibling.fill("#topic-query", "二");
  await sibling.click("#save-topic");
  await page.locator("#saved-topics button").filter({hasText: "另一课题"}).waitFor();
  assert.equal(await page.inputValue("#topic-name"), "保留草稿");
  assert.equal(await query.inputValue(), exact + "乙");
  await query.fill(exact);
  await page.click("#save-topic");
  await submit.click();
  await state.filter({hasText: /命中 2 · 实取 2/}).waitFor();
  assert.deepEqual(requests, [{query: exact, start: "", end: ""}]);

  await query.fill("摘要超时");
  await submit.click();
  await state.filter({hasText: /超时.*命中 2 · 实取 0/}).waitFor({timeout: 20000});
  await page.waitForTimeout(500); // Allow the late summary to return before checking storage.
  await page.reload();
  await page.locator("#saved-topics button").filter({hasText: "保留草稿"}).click();
  const all = page.locator("#collection > .exports");
  const log = await csv(all, "检索记录");
  assert.equal(log.length, 2);
  assert.equal(log[0].query, exact);
  assert.deepEqual([log[1].state, log[1].reason, log[1].hit_count, log[1].fetched_count],
    ["failed", "timeout", "2", "0"]);
  assert.deepEqual((await csv(all, "待筛题录")).map(row => row.pmid), ["900111001", "900111002"]);
  await page.click("#create-topic");
  await page.fill("#topic-name", "重置草稿");
  sibling.on("dialog", dialog => dialog.accept());
  await sibling.click("#reset");
  await page.locator("#editor").waitFor({state: "hidden"});
  assert.equal(await page.locator("#saved-topics button").count(), 0);
  await page.context().close();
  console.log("query length, summary deadline and cross-tab drafts passed");
}

(async () => {
  const browser = await chromium.launch();
  try {
    console.log("Chromium", browser.version());
    if (integrated) await checkBoundaries(browser);
    for (const scheme of ["light", "dark"]) {
      const a = await open(browser, 1280, scheme);
      await exercise(a);
      const b = await open(browser, 360, scheme);
      await exercise(b);
      for (const session of [a, b]) {
        const {page} = session;
        await page.fill("#topic-query", "延迟");
        await Promise.all([page.waitForRequest("**/api/pubmed/search"), page.click("#editor .primary")]);
        await page.click("#create-topic");
        await page.fill("#topic-name", "另一个草稿");
        assert.equal(await page.innerText("#collection"), "");
        await page.click("#reset");
        session.release();
        if (integrated) await page.waitForTimeout(800);
        await page.reload();
        assert.equal(await page.locator("#saved-topics button").count(), 0);
        if (session === a) {
          await b.page.reload();
          await b.page.click("#saved-topics button");
          assert.equal(await b.page.locator("#collection details").count(), integrated ? 10 : 11);
        }
        await page.context().close();
      }
      assert.deepEqual(errors, []);
      console.log(scheme, "1280 + 360 passed");
    }
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error, errors); process.exitCode = 1; });
