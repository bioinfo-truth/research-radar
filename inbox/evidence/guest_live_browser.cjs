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

async function checkSuggestions(browser, width, scheme) {
  const {page, requests} = await open(browser, width, scheme);
  const traffic = [];
  page.on("request", request => traffic.push(request.url()));
  let accept = false;
  page.removeAllListeners("dialog");
  page.on("dialog", dialog => accept ? dialog.accept() : dialog.dismiss());
  const topic = "sleep duration and memory";
  const query = page.locator("#topic-query");
  const edited = '"sleep duration"\nAND "working memory"';
  const actual = edited.replace("\n", " ");
  responses.set(actual, result(records.slice(0, 2)));
  await page.click("#create-topic");
  assert.equal(await page.locator("#editor :is(input,textarea):visible").count(), 1);
  await page.click("#generate");
  assert.match(await page.innerText("#draft-note"), /填写课题/);
  await page.fill("#topic-name", "星砂词甲<img>");
  await page.click("#generate");
  assert.match(await page.innerText("#suggestions"), /待确认.*星砂词甲（未纳入）、<img>（未纳入）/);
  assert.equal(await page.locator("#suggestions img").count(), 0);
  for (const [name, phrase, recommended, alternative] of [
    ["睡眠质量研究，不要RCT", "不要RCT", '"sleep quality"', "sleep"],
    ["sleep quality, no RCT", "no RCT", '"sleep quality"', "sleep"],
    ["无糖尿病的成年人睡眠质量", "无糖尿病", 'adults AND "sleep quality"', "adults AND sleep"],
    ["失眠与不运动", "不运动", "insomnia", "insomnia[Title]"],
    ["失眠与未运动", "未运动", "insomnia", "insomnia[Title]"],
    ["睡眠质量研究，剔除RCT", "剔除RCT", '"sleep quality"', "sleep"],
    ["sleep quality, exclude RCT", "exclude RCT", '"sleep quality"', "sleep"],
    ["sleep quality, omitted RCT", "omitted RCT", '"sleep quality"', "sleep"]
  ]) {
    accept = true;
    await page.fill("#topic-name", name);
    await page.click("#generate");
    const panel = page.locator("#suggestions");
    assert.equal(await query.inputValue(), recommended);
    assert.equal(await page.textContent("#query-preview"), recommended);
    assert((await panel.locator(".uncertain").innerText()).includes(phrase + "（未纳入）"));
    assert.doesNotMatch((await panel.innerText()).replace(phrase, ""),
      /RCT|随机对照|randomi|diabetes|exercise|糖尿病|运动|exclud|omit|剔除|\bNOT\b/i);
    assert.deepEqual(await panel.locator("article p:first-of-type").allTextContents(),
      [recommended, alternative]);
    if (process.env.GUEST_SCREENSHOTS && name.startsWith("睡眠质量")) {
      await page.screenshot({fullPage: true,
        path: path.join(process.env.GUEST_SCREENSHOTS, "negative-" + width + "-" + scheme + ".png")});
    }
    const other = panel.locator("article button").last();
    await other.click();
    assert.equal(await page.textContent("#query-preview"), alternative);
    accept = false;
    await query.fill(edited);
    await other.click();
    await page.click("#generate");
    assert.equal(await query.inputValue(), edited);
    assert.equal(await page.textContent("#query-preview"), actual);
    assert.deepEqual(traffic, []);
  }
  for (const [name, expected] of [
    ["失眠与运动", "insomnia AND exercise"],
    ["糖尿病的成年人睡眠质量", 'diabetes AND adults AND "sleep quality"'],
    ["菌群移植治疗溃疡性结肠炎", '("fecal microbiota transplantation" OR "faecal microbiota transplantation" OR FMT) AND "ulcerative colitis"'],
    ["FMT 治疗溃疡性结肠炎的随机对照试验", '("fecal microbiota transplantation" OR "faecal microbiota transplantation" OR FMT) AND "ulcerative colitis" AND ("randomized controlled trial" OR "randomised controlled trial" OR RCT)'],
    ["IS 与高血压", "IS AND hypertension"],
    ["X-ON-7 与失眠", "X-ON-7 AND insomnia"],
    ["非随机对照试验与睡眠质量", '"sleep quality"'],
    ["儿童焦虑与 ZLQ-7", "children AND anxiety AND ZLQ-7"]
  ]) {
    accept = true;
    await page.fill("#topic-name", name);
    await page.click("#generate");
    assert.equal(await query.inputValue(), expected);
    assert.equal(await page.textContent("#query-preview"), expected);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    if (name.startsWith("非")) {
      assert.match(await page.innerText("#suggestions"), /待确认.*非随机对照试验（未纳入）/);
      assert.doesNotMatch(await page.innerText("#suggestions"), /RCT|randomi/i);
      if (process.env.GUEST_SCREENSHOTS) await page.screenshot({fullPage: true,
        path: path.join(process.env.GUEST_SCREENSHOTS, "design-" + width + "-" + scheme + ".png")});
    }
    if (name.includes("ZLQ")) assert.match(await page.innerText("#suggestions"), /待确认.*ZLQ-7（已纳入）/);
    if (name.startsWith("FMT") && process.env.GUEST_SCREENSHOTS) await page.screenshot({fullPage: true,
      path: path.join(process.env.GUEST_SCREENSHOTS, "fmt-" + width + "-" + scheme + ".png")});
  }
  await page.fill("#topic-name", topic);
  await page.press("#topic-name", "Enter");
  await page.click("#generate");
  assert.equal(await page.evaluate(() => document.activeElement.id), "suggestions");
  assert.equal(await query.inputValue(), '"sleep duration" AND memory');
  assert.match(await page.innerText("#suggestions"), /放宽为 sleep/);
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  if (process.env.GUEST_SCREENSHOTS) await page.screenshot({fullPage: true,
    path: path.join(process.env.GUEST_SCREENSHOTS, "draft-" + width + "-" + scheme + ".png")});
  accept = false;
  await query.fill(edited);
  const broader = page.getByRole("button", {name: "采用拓宽式"});
  await broader.click();
  await page.click("#generate");
  assert.equal(await query.inputValue(), edited);
  accept = true;
  await broader.click();
  assert.equal(await query.inputValue(), "sleep AND memory");
  await page.click("#undo-query");
  assert.equal(await query.inputValue(), edited);
  await page.fill("#topic-name", "异常");
  accept = false;
  await page.click("#editor .primary");
  assert.deepEqual(requests, []);
  await page.click("#generate");
  assert.match(await page.innerText("#draft-note"), /复核/);
  assert.equal(await query.inputValue(), edited);
  await page.fill("#topic-name", topic);
  await page.press("#topic-name", "Enter");
  await page.fill("#topic-start", "2025-01-01");
  await page.fill("#topic-end", "2025-01-03");
  await page.click("#save-topic");
  assert.equal(await page.textContent("#query-preview"), actual);
  assert.equal(await page.locator("#collection details").count(), 0);
  assert.deepEqual(requests, []);
  assert.deepEqual(traffic, []);
  await page.evaluate(() => {
    const button = document.querySelector("#editor .primary");
    button.click();
    button.click();
  });
  await page.locator("#collection details").waitFor();
  assert.deepEqual(requests, [{query: actual, start: "2025-01-01", end: "2025-01-03"}]);
  assert.deepEqual(traffic, [root + "api/pubmed/search"]);
  await page.reload();
  await page.click("#saved-topics button");
  assert.equal(await page.inputValue("#topic-name"), topic);
  assert.equal(await query.inputValue(), actual);
  assert((await page.innerText("#collection summary")).includes(actual));
  const all = page.locator("#collection > .exports");
  const [row] = await csv(all, "检索记录");
  assert.equal(row.query, actual);
  assert.equal(row.start, "2025-01-01");
  assert.equal(row.end, "2025-01-03");
  await page.click("#collection summary");
  const round = page.locator("#collection details");
  assert.deepEqual(await csv(round, "检索记录"), [row]);
  for (const area of [all, round]) {
    assert.deepEqual((await csv(area, "待筛题录")).map(x => x.batch_ids), [row.batch_id, row.batch_id]);
  }
  await page.click("#create-topic");
  await page.click("#manual");
  await query.fill("甲".repeat(299) + "𠮷乙");
  await page.click("#save-topic");
  assert.match(await page.innerText("#search-state"), /超过 300/);
  await query.fill(topic);
  await page.click("#save-topic");
  await page.reload();
  assert.equal(await page.locator("#saved-topics button").filter({hasText: topic}).count(), 2);
  assert.equal(requests.length, 1);
  // Open a v1 record with no suggestion metadata and retain its original batch.
  await page.evaluate(() => {
    const state = JSON.parse(localStorage.getItem(storageKey));
    const old = state.searches[0];
    for (const input of [old.saved, old.last, ...old.batches]) delete input.basis;
    localStorage.setItem(storageKey, JSON.stringify(state));
  });
  await page.reload();
  await page.locator("#saved-topics button").first().click();
  assert.equal(await query.inputValue(), actual);
  assert.match(await page.innerText("#search-state"), /已保存.*已执行/);
  await page.fill("#topic-name", "修改课题");
  await page.click("#save-topic");
  await page.reload();
  await page.locator("#saved-topics button").first().click();
  assert.match(await page.innerText("#draft-note"), /复核/);
  assert.deepEqual(await csv(all, "检索记录"), [row]);
  assert.equal(requests.length, 1);
  await page.context().close();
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
  await page.click("#manual");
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

async function checkExclusionSearch(browser, width, scheme) {
  const {page, requests} = await open(browser, width, scheme);
  const traffic = [];
  page.on("request", request => traffic.push(request.url()));
  const topic = "sleep quality, exclude RCT";
  const payload = {query: '"sleep quality"', start: "", end: ""};
  responses.set(payload.query, result(records.slice(0, 2)));
  await page.click("#create-topic");
  await page.fill("#topic-name", topic);
  await page.click("#generate");
  await page.click("#save-topic");
  assert.equal(await page.textContent("#query-preview"), payload.query);
  assert.equal(await page.locator("#collection details").count(), 0);
  if (process.env.GUEST_SCREENSHOTS) await page.screenshot({fullPage: true,
    path: path.join(process.env.GUEST_SCREENSHOTS, "exclude-" + width + "-" + scheme + ".png")});
  assert.deepEqual(traffic, []);
  await page.locator("#editor .primary").dblclick({delay: 75});
  await page.locator("#collection details").waitFor();
  assert.deepEqual(traffic, [root + "api/pubmed/search"]);
  assert.deepEqual(requests, [payload]);
  await page.reload();
  await page.click("#saved-topics button");
  assert.equal(await page.inputValue("#topic-name"), topic);
  assert.equal(await page.inputValue("#topic-query"), payload.query);
  assert.equal(await page.locator("#collection details").count(), 1);
  assert.ok((await page.innerText("#collection summary")).includes(payload.query));
  await page.click("#collection summary");
  const all = page.locator("#collection > .exports");
  const round = page.locator("#collection details");
  const rows = await csv(all, "检索记录");
  assert.equal(rows.length, 1);
  assert.equal(rows[0].query, payload.query);
  assert.deepEqual(await csv(round, "检索记录"), rows);
  for (const area of [all, round]) {
    assert.deepEqual((await csv(area, "待筛题录")).map(row => row.batch_ids),
      [rows[0].batch_id, rows[0].batch_id]);
  }
  assert.deepEqual(requests, [payload]);
  await page.context().close();
}

async function checkReviewCases(browser, width, scheme) {
  const {page, requests} = await open(browser, width, scheme);
  const submit = page.locator("#editor .primary");
  const query = page.locator("#topic-query");
  const name = page.locator("#topic-name");
  const payload = {query: "diabetes AND hypertension", start: "2025-01-01", end: "2025-01-03"};
  responses.set(payload.query, result([]));
  await page.click("#create-topic");
  await name.fill("糖尿病与高血压的相关性");
  await page.click("#generate");
  assert.equal(await query.inputValue(), payload.query);
  await query.fill("diabetes\nAND hypertension");
  await page.fill("#topic-start", payload.start);
  await page.fill("#topic-end", payload.end);
  await page.click("#save-topic");
  assert.deepEqual(requests, []);
  await submit.dblclick({delay: 75});
  await page.locator("#search-state").filter({hasText: "无结果"}).waitFor();
  assert.deepEqual(requests, [payload]);
  await page.reload();
  await page.click("#saved-topics button");
  const history = page.locator("#collection details");
  const all = page.locator("#collection > .exports");
  assert.equal(await history.count(), 1);
  const rows = await csv(all, "检索记录");
  assert.equal(rows.length, 1);
  assert.equal(rows[0].query, payload.query);
  if (process.env.GUEST_SCREENSHOTS) await page.screenshot({fullPage: true,
    path: path.join(process.env.GUEST_SCREENSHOTS, "single-" + width + "-" + scheme + ".png")});
  await submit.click();
  await history.nth(1).waitFor();
  assert.deepEqual(requests, [payload, payload]);
  assert.equal((await csv(all, "检索记录")).length, 2);

  await page.click("#create-topic");
  await page.click("#manual");
  await query.fill("sleep");
  await page.click("#save-topic");
  page.removeAllListeners("dialog");
  let confirmations = 0;
  page.on("dialog", dialog => {
    confirmations++;
    return dialog.dismiss();
  });
  for (const refresh of [false, true]) {
    if (refresh) {
      await page.reload();
      await page.locator("#saved-topics button").filter({hasText: "sleep"}).click();
    }
    await name.fill("运动与焦虑");
    assert.match(await page.innerText("#draft-note"), /复核/);
    await submit.click();
    assert.equal(await query.inputValue(), "sleep");
    assert.equal(requests.length, 2);
  }
  assert.equal(confirmations, 2);
  await page.context().close();
}

async function checkBoundaries(browser) {
  const {page, requests} = await open(browser, 360, "light");
  const sibling = await page.context().newPage();
  await sibling.goto(root);
  await page.click("#create-topic");
  await page.fill("#topic-name", "保留草稿");
  await page.click("#manual");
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
  await sibling.click("#manual");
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
      for (const width of [1280, 360]) {
        await checkExclusionSearch(browser, width, scheme);
        await checkReviewCases(browser, width, scheme);
        await checkSuggestions(browser, width, scheme);
      }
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
