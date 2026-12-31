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

async function open(browser, width, colorScheme, generations, timezoneId) {
  const context = await browser.newContext({viewport: {width, height: width === 1440 ? 900 : 800}, colorScheme,
    timezoneId, acceptDownloads: true, serviceWorkers: "block"});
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
        if (generations && req.url() === root + "api/pubmed/suggest") {
          generations.push(req.postDataJSON());
          return;
        }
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

// The click returns before the storage lock and revision transaction finish.
// A prior saved version can still be visible while the submit button is disabled.
async function saveTopic(page) {
  await page.click("#save-topic");
  const state = page.locator("#editor:has(.primary:enabled) #search-state");
  await state.filter({hasText: /^(已保存 v\d+|.*保存失败)/}).waitFor();
  const message = await state.innerText();
  assert.doesNotMatch(message, /保存失败/);
  assert.match(message, /^已保存 v\d+/);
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

// No response interception here. Only the Python bibliography transport is synthetic.
async function checkTermScope(browser) {
  const generations = [];
  const {page, requests} = await open(browser, 360, "dark", generations);
  for (const [topic, terms] of [
    ["空气污染与非小细胞肺癌", [/air pollution/i, /non[- ]small cell lung cancer/i]],
    ["air pollution and non-small cell lung cancer", [/air pollution/i, /non[- ]small cell lung cancer/i]],
    ["运动与不孕症", [/exercise/i, /infertility/i]],
    ["运动与高血压，儿童不纳入", []]
  ]) {
    await page.click("#create-topic");
    await page.fill("#topic-name", topic);
    const started = Date.now();
    await page.click("#generate");
    await page.locator("#suggestions").waitFor({timeout: 30000});
    const draft = await page.inputValue("#topic-query");
    console.log("Term scope", Date.now() - started, "ms", draft || "clarify");
    const choices = await page.locator("#suggestions article p:first-of-type").allTextContents();
    if (terms.length) {
      assert(choices.length >= 2);
      for (const value of [draft, ...choices]) {
        assert.match(value, / AND /);
        for (const term of terms) assert.match(value, term);
      }
    } else {
      assert.equal(draft, "");
      assert.deepEqual(choices, []);
      assert.match(await page.innerText("#suggestions"), /否定范围/);
    }
  }
  assert.equal(generations.length, 4);
  assert.deepEqual(requests, []);
  await page.context().close();
}

async function checkInference(browser, width, scheme) {
  const generations = [];
  const {page, requests} = await open(browser, width, scheme, generations);
  const topic = "夜班工作与偏头痛";
  await page.click("#create-topic");
  await page.fill("#topic-name", topic);
  const started = Date.now();
  await page.click("#generate");
  await page.locator("#suggestions article").first().waitFor({timeout: 30000});
  const query = page.locator("#topic-query");
  const draft = await query.inputValue();
  console.log("Inference", width, Date.now() - started, "ms", draft);
  assert.match(draft, /night shift work/i);
  assert.match(draft, /migraine/i);
  assert.match(draft, / AND /);
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  const edited = draft + ' AND "headache"[tiab]';
  await query.fill(edited);
  await page.fill("#topic-start", "2025-01-01");
  await page.fill("#topic-end", "2025-01-03");
  await saveTopic(page);
  assert.deepEqual(generations, [{topic}]);
  assert.deepEqual(requests, []);
  for (const [i, value] of [edited, "二"].entries()) {
    if (i) await query.fill(value);
    assert.equal(await page.textContent("#query-preview"), value);
    await page.evaluate(() => {
      const button = document.querySelector("#editor .primary");
      button.click();
      button.click();
    });
    await page.locator("#collection details").nth(i).waitFor();
    assert.equal(requests.length, i + 1);
    assert.deepEqual(requests[i], {query: value, start: "2025-01-01", end: "2025-01-03"});
  }
  await page.reload();
  await page.click("#saved-topics button");
  assert.equal(await page.inputValue("#topic-name"), topic);
  assert((await page.innerText("#collection")).includes(edited));
  const all = page.locator("#collection > .exports");
  const log = await csv(all, "检索记录");
  assert.deepEqual(log.map(r => r.query), [edited, "二"]);
  const works = await csv(all, "待筛题录");
  assert.deepEqual(works.map(r => r.pmid), records.map(r => r.pmid));
  assert.equal(works[1].batch_ids, log.map(r => r.batch_id).join("|"));
  assert.deepEqual(generations, [{topic}]);
  assert.equal(requests.length, 2);
  await page.context().close();
}

// Synthetic protocol fixtures only. Real inference is checked during integration.
async function checkAgent(browser, width, scheme) {
  const {page, requests} = await open(browser, width, scheme);
  const topic = "睡眠与记忆";
  const ready = {
    state: "ready", unresolved: ["<img>请核对"],
    concepts: [{role: "core", source: "睡眠", terms: ["sleep"], reason: "原词"},
      {role: "optional", source: "记忆", terms: ["memory"], reason: "可选结局"}],
    candidates: [{kind: "broader", query: "sleep", reason: "移除结局"},
      {kind: "recommended", query: "sleep AND memory", reason: "保留两个概念"}]
  };
  let reply = {json: ready};
  const calls = [];
  await page.context().addCookies([{url: root, name: "test", value: "omit"}]);
  await page.route("**/api/pubmed/suggest", async route => {
    const request = route.request();
    calls.push([request.url(), request.method(), request.postDataJSON(),
      await request.headerValue("cookie"), await request.headerValue("authorization")]);
    return reply ? route.fulfill(reply) : route.abort();
  });
  await page.click("#create-topic");
  assert.match(await page.innerText("#topic-help"), /仅.*本站服务器.*患者/);
  const query = page.locator("#topic-query");
  const generate = page.locator("#generate");
  const panel = page.locator("#suggestions");
  await page.fill("#topic-name", "界".repeat(1400));
  await generate.click();
  assert.match(await page.innerText("#draft-note"), /过长/);
  await page.fill("#topic-name", " " + topic + " ");
  await page.evaluate(() => {
    document.querySelector("#generate").click();
    document.querySelector("#generate").click();
  });
  await panel.waitFor();
  assert.deepEqual(calls, [[root + "api/pubmed/suggest", "POST", {topic}, null, null]]);
  assert.equal(await query.inputValue(), "sleep AND memory");
  assert.match(await panel.innerText(), /可选.*记忆/);
  assert.equal(await panel.locator("img").count(), 0);
  await panel.locator("summary").click();
  assert.match(await panel.locator("details").innerText(), /sleep/);
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.fill("#topic-start", "2025-01-01");
  await page.fill("#topic-end", "2025-01-03");
  await page.getByRole("button", {name: "采用拓宽式"}).click();
  assert.equal(await query.inputValue(), "sleep");
  await query.fill("二");
  assert.match(await page.innerText("#date-preview"), /2025-01-01 至 2025-01-03/);
  await saveTopic(page);
  await generate.click();
  await panel.waitFor();
  assert.deepEqual(calls[1], calls[0]);
  assert.equal(await query.inputValue(), "二");
  reply = {json: {...ready, state: "clarify", candidates: [], unresolved: ["请补充结局"]}};
  await generate.click();
  await panel.getByText(/请补充结局/).waitFor();
  assert.equal(await panel.locator("article").count(), 0);
  for (const [response, message] of [[null, "连接中断"], [{json: {}}, "无效"],
    [{status: 503, body: "private"}, "未配置"], [{status: 429}, "繁忙"], [{status: 504}, "超时"]]) {
    reply = response;
    await generate.click();
    await page.locator("#draft-note").filter({hasText: message}).waitFor();
    assert.doesNotMatch(await page.innerText("#draft-note"), /private/);
    assert.equal(await query.inputValue(), "二");
  }
  // Simulate a transport that ignores abort and resolves after the editor changed.
  await page.evaluate(data => {
    const schedule = window.setTimeout;
    window.setTimeout = (fn, delay, ...args) => {
      if (delay === 120000) window.expire = fn;
      return schedule(fn, delay, ...args);
    };
    const original = window.fetch;
    window.fetch = (url, options) => {
      if (!url.endsWith("/suggest")) return original(url, options);
      return new Promise(resolve => {
        window.finish = () => resolve(Response.json(data));
      });
    };
  }, ready);
  await generate.click();
  await page.evaluate(() => window.expire());
  assert.match(await page.innerText("#draft-note"), /超时/);
  assert.equal(await page.evaluate(() => document.activeElement.id), "generate");
  await page.evaluate(() => window.finish());
  assert(await panel.isHidden());
  await generate.click();
  await query.fill("");
  await page.evaluate(() => window.finish());
  await panel.waitFor();
  assert.equal(await query.inputValue(), "");
  assert.equal(await page.evaluate(() => document.activeElement.id), "topic-query");
  await query.fill("二");
  for (const selector of ["#cancel-generation", "#manual", "#topic-name", "#create-topic"]) {
    await generate.click();
    if (selector === "#topic-name") await page.fill(selector, "新题");
    else await page.click(selector);
    await page.evaluate(() => window.finish());
    await generate.waitFor();
    assert(await generate.isEnabled());
    assert(await panel.isHidden());
    assert.equal(await query.inputValue(), selector === "#create-topic" ? "" : "二");
  }
  await page.click("#saved-topics button:first-child");
  assert.deepEqual(requests, []);
  await page.click("#editor .primary");
  await page.locator("#collection details").waitFor();
  assert.deepEqual(requests, [{query: "二", start: "2025-01-01", end: "2025-01-03"}]);
  await page.context().close();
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
  await page.click("#rules");
  assert.match(await page.innerText("#draft-note"), /填写课题/);
  await page.fill("#topic-name", "星砂词甲<img>");
  await page.click("#rules");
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
    await page.click("#rules");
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
    await page.click("#rules");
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
    await page.click("#rules");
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
  await page.click("#rules");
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
  await page.click("#rules");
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
  await page.click("#rules");
  assert.match(await page.innerText("#draft-note"), /复核/);
  assert.equal(await query.inputValue(), edited);
  await page.fill("#topic-name", topic);
  await page.press("#topic-name", "Enter");
  await page.fill("#topic-start", "2025-01-01");
  await page.fill("#topic-end", "2025-01-03");
  await saveTopic(page);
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
  await saveTopic(page);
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
  await saveTopic(page);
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
  await page.click("#date-all");
  await search(first, /命中 2 · 实取 2 条 · 待筛 2 篇/);
  assert.deepEqual(requests, [{query: first, start: "", end: ""}]);
  assert.equal(await page.locator("#round img").count(), 0);
  assert.equal(await page.locator("#round a").first().getAttribute("href"), "https://pubmed.ncbi.nlm.nih.gov/900111001/");
  assert.match(await page.innerText("#round"), /练习作者 · 虚构期刊 · 2025 · DOI 10.1234/);
  await saveTopic(page);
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
  await page.click("#rules");
  await page.click("#date-all");
  await saveTopic(page);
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
  await page.click("#rules");
  assert.equal(await query.inputValue(), payload.query);
  await query.fill("diabetes\nAND hypertension");
  await page.fill("#topic-start", payload.start);
  await page.fill("#topic-end", payload.end);
  await saveTopic(page);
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
  await saveTopic(page);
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
  await page.click("#date-all");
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
  await saveTopic(sibling);
  await page.locator("#saved-topics button").filter({hasText: "另一课题"}).waitFor();
  assert.equal(await page.inputValue("#topic-name"), "保留草稿");
  assert.equal(await query.inputValue(), exact + "乙");
  await query.fill(exact);
  await saveTopic(page);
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

// Exercise the actual grounding and omission messages with synthetic model rows.
async function checkPartialScope(browser, width) {
  const {page, requests} = await open(browser, width, width === 360 ? "dark" : "light");
  const base = [["睡眠", "sleep"], ["记忆", "memory"]];
  const chinese = [["噪声", "noise"], ["睡眠", "sleep"]];
  const english = [["noise", "noise"], ["sleep", "sleep"]];
  const tag = ["甲项", "alpha", "", "uncertain"];
  const positions = (source, term) => {
    // Keep the other labels disjoint from the term under test. In particular,
    // the grounder cannot resolve a separate 睡眠 inside an earlier 睡眠不足.
    const row = [source, term];
    const noise = ["噪声", "noise"], memory = ["记忆", "memory"];
    return [
      [source + "，研究噪声与记忆及甲项", [row, noise, memory, tag]],
      ["噪声，" + source + "，记忆及甲项", [noise, row, memory, tag]],
      ["研究噪声与记忆及甲项，" + source, [noise, memory, tag, row]]
    ];
  };
  const intact = [["非小细胞肺癌", "non-small cell lung cancer"], ["不孕症", "infertility"],
    ["睡眠不足", "insufficient sleep"], ["无症状感染", "asymptomatic infection"],
    ["non-invasive ventilation", "non-invasive ventilation"]];
  // Same question, different translations on either side of the exclusion.
  // Select every available group to check the exact draft, including omissions.
  const paired = [
    ["听力损失", "hearing impairment", "hearing loss", "hearing loss"],
    ["听力损失", "hearing loss", "hearing loss", "hearing loss"],
    ["hearing loss", "hearing loss", "听力损失", "hearing impairment"],
    ["hearing loss", "hearing loss", "听力损失", "hearing loss"],
    ["睡眠", "slumber", "sleep", "sleep"],
    ["睡眠", "sleep", "sleep", "sleep"],
    ["听力损失", "hearing impairment", "睡眠", "sleep", true],
    ["睡眠", "sleep", "听力损失", "hearing impairment", true]
  ].map(([source, term, excluded, other, independent]) => [
    "研究噪声与 " + source + " 及甲项，排除 " + excluded,
    [["噪声", "noise"], [source, term], tag, [excluded, other, "", "excluded"]],
    independent ? ["noise", term] : ["noise"]
  ]);
  const cases = [
    ...paired,
    ...["optional", "uncertain"].map(role => [
      "噪声与 hearing loss 及听力损失和甲项",
      [["噪声", "noise"], ["hearing loss", "hearing loss"], ["听力损失", "hearing impairment", "", role], tag],
      ["noise"]
    ]),
    ["hearing loss 及甲项，排除听力损失",
      [["hearing loss", "hearing loss"], tag, ["听力损失", "hearing impairment", "", "excluded"]]],
    ...["儿童和青少年都跳过", "儿童/青少年都跳过", "跳过儿童", "跳过", "skip children"]
      .flatMap(source => positions(source, "children")),
    // Neither a familiar source with a wrong translation nor a single
    // matching synonym in a conflicting group should enable insertion.
    ["睡眠不足与甲项", [["睡眠不足", "sleep"]]],
    ["睡眠不足与甲项", [["睡眠不足", "insufficient sleep", "children"]]],
    ["不孕症与甲项", [["不孕症", "pregnancy"]]],
    // A trailing restriction can govern every member, even when the last
    // phrase is swallowed by a model label and no omission is reported.
    ["噪声与睡眠，儿童和青少年都跳过", chinese],
    ["噪声与睡眠，儿童和青少年都别纳入", chinese],
    ["noise and sleep, children and adolescents left out", english],
    ["noise and sleep, children and adolescents filtered out", english],
    ["噪声与睡眠，受训者及新手一律跳过", [...chinese, ["受训者", "trainees"]]],
    ["noise and sleep, trainees and beginners both left out", [...english, ["trainees", "trainees"]]],
    ["噪声与睡眠，儿童和青少年都跳过", [...chinese, ["青少年都跳过", "adolescents", "", "uncertain"]]],
    ["noise and sleep, children and adolescents left out",
      [...english, ["adolescents left out", "adolescents", "", "uncertain"]]],
    ["儿童与新手统一另行处理", [["儿童", "children"]]],
    ["trainees and beginners handled separately", [["trainees", "trainees"]]],
    ["儿童与新手统一另行处理及甲项", [["儿童", "children"], ["新手统一另行处理", "beginners"]]],
    ["noise and sleep, trainees and beginners handled separately and X",
      [...english, ["trainees", "trainees"], ["beginners handled separately", "beginners"]]],
    ["儿童与新手统一另行处理及甲项", [["儿童与新手统一另行处理", "children"]]],
    ["noise and sleep, children and adolescents left out",
      [...english, ["adolescents", "adolescents"], ["left", "left"], ["out", "out", "", "uncertain"]]],
    ["噪声与睡眠，勿纳入儿童", chinese],
    ["噪声与睡眠，过滤掉儿童", chinese],
    ["noise and sleep, leave out children", english],
    ["noise and sleep, other than children", english],
    // Unrecognized modifiers before and after recovered groups must also fail closed.
    ["噪声与睡眠，跳过儿童及甲项", chinese],
    ["noise and sleep, set aside children", english],
    ["噪声与睡眠，儿童另算", chinese],
    ["噪声，跳过睡眠及甲项", chinese],
    ["睡眠与记忆，儿童除外", base],
    ["睡眠与记忆，除儿童以外", base],
    ["睡眠与记忆，儿童 除 外", base],
    ["睡眠与记忆，儿童不纳入", base],
    ["睡眠与记忆，除儿童", base],
    ["睡眠与记忆，儿童除外，甲项", [...base, ["儿童除外", "children"]]],
    ["睡眠与工作记忆及甲项", [["睡眠", "sleep"], ["工作记忆", "working memory"]], "working memory"],
    ...intact.flatMap(([source, term]) => [
      [source + "与甲项", [[source, term]], term],
      ...positions(source, term).map(([topic, rows], index) => [topic, rows, term, index])
    ])
  ];
  const replies = JSON.parse(require("node:child_process").execFileSync("python3", ["-B", "-c", `
import json, sys
from inbox.test_guest_agent import draft, row
print(json.dumps([draft(topic, *(row(*pair) for pair in pairs))
                  for topic, pairs, *_ in json.load(sys.stdin)]))
`], {cwd: path.resolve(__dirname, "../.."), input: JSON.stringify(cases)}));
  // The same topic can have several different grounding results.
  let index = 0;
  await page.route("**/api/pubmed/suggest", route => {
    assert.equal(route.request().postDataJSON().topic, cases[index][0]);
    return route.fulfill({json: replies[index++]});
  });
  const editor = page.locator("#topic-query");
  const boxes = page.locator("#suggestions input");
  const apply = page.getByRole("button", {name: /填入部分草稿/});
  for (const [topic, , term, position] of cases) {
    assert.equal(replies[index].state, "clarify", topic);
    await page.click("#create-topic");
    await page.fill("#topic-name", topic);
    await page.click("#generate");
    await page.locator("#suggestions .uncertain").waitFor();
    assert.equal(await editor.inputValue(), "");
    if (Array.isArray(term)) {
      assert.equal(await boxes.count(), term.length, topic);
      assert.equal(await page.locator("#suggestions input:checked").count(), 0);
      for (const box of await boxes.all()) await box.check();
      await apply.click();
      const expected = term.map(word => '"' + word + '"[tiab]').join(" AND ");
      assert.equal(await editor.inputValue(), expected);
      assert.equal(await page.innerText("#query-preview"), expected);
    } else if (!term) {
      assert.equal(await boxes.count(), 0, topic);
      assert.equal(await apply.count(), 0);
      await editor.fill("手改");
      assert.equal(await page.innerText("#query-preview"), "手改");
    } else {
      if (position !== undefined) assert.equal(await boxes.count(), 3, topic);
      await (position === undefined ? boxes.last() : boxes.nth(position)).check();
      await apply.click();
      assert.equal(await editor.inputValue(), '"' + term + '"[tiab]');
    }
    assert.equal(await page.locator("#collection details").count(), 0);
    assert.deepEqual(requests, []);
  }
  assert.equal(index, cases.length);
  await page.context().close();
}

async function checkConsent(browser, width) {
  const {page, requests} = await open(browser, width, "light");
  const name = page.locator("#topic-name");
  const draft = page.locator("#topic-query");
  const apply = page.getByRole("button", {name: /填入部分草稿/});
  const boxes = page.locator("#suggestions input");
  const combined = page.locator("#save-search");
  const topic = "运动、听力损失、丙、丁、戊，排除己";
  const concepts = [
    ["运动", "core", ["exercise"]], ["听力损失", "core", ["hearing loss", "hearing impairment"]],
    ["丙", "core", []], ["丁", "uncertain", ["delta"]],
    ["戊", "core", ["bad OR syntax"]], ["己", "excluded", ["HEARING IMPAIRMENT"]]
  ].map(([source, role, terms]) => ({source, role, terms, reason: role}));
  await page.route("**/api/pubmed/suggest", route => route.fulfill({json: {
    state: "clarify", concepts, unresolved: ["待核对丁"], candidates: []
  }}));
  await page.click("#create-topic");
  await name.fill(topic);
  await page.click("#generate");
  await apply.waitFor();
  assert.equal(await boxes.count(), 1);
  await draft.fill("二");
  await boxes.check();
  page.removeAllListeners("dialog");
  page.once("dialog", dialog => dialog.dismiss());
  await apply.click();
  assert.equal(await draft.inputValue(), "二");
  page.once("dialog", dialog => dialog.accept());
  await apply.click();
  assert.equal(await draft.inputValue(), '"exercise"[tiab]');
  await page.click("#undo-query");
  assert.equal(await draft.inputValue(), "二");
  await page.click("#create-topic");
  assert.equal(await boxes.count(), 0);
  await page.click("#manual");
  await draft.fill("空");
  await page.click("#editor .primary");
  await page.locator("#collection details").waitFor();
  assert.equal(requests.length, 1);
  assert.equal(await page.evaluate(() => localStorage.getItem("research-radar-guest-pubmed-v1")), null);
  requests.length = 0;
  await page.locator("#saved-topics button").filter({hasText: topic}).click();
  assert(await apply.isDisabled());
  await name.fill("新题");
  assert.equal(await boxes.count(), 0);
  await name.press("Enter");
  page.once("dialog", dialog => dialog.dismiss());
  await combined.click();
  await draft.fill(" 二 ");
  await page.click("#date-all");
  await page.fill("#topic-start", "2025-01-01");
  await combined.click();
  await page.fill("#topic-end", "2025-01-03");
  await draft.evaluate(el => { el.value = "空"; });
  await combined.click();
  assert.match(await page.innerText("#search-state"), /核对预览/);
  await draft.fill(" 二 ");
  // Hold the real lock across the first save so even a fast browser sees
  // the in-flight draft. Fail the write after release, then test combined save.
  await page.evaluate(() => {
    const original = Storage.prototype.setItem;
    window.failedWrites = 0;
    Storage.prototype.setItem = function (key, value) {
      if (this !== localStorage || key !== storageKey) return original.call(this, key, value);
      window.failedWrites++;
      throw new Error("quota");
    };
    window.restoreWrites = () => { Storage.prototype.setItem = original; };
    window.lockDone = navigator.locks.request(storageKey, () =>
      new Promise(resolve => { window.releaseSave = resolve; }));
  });
  await page.waitForFunction(() => !!window.releaseSave);
  const state = page.locator("#search-state");
  const submit = page.locator("#editor .primary");
  await page.click("#save-topic");
  assert(await submit.isDisabled());
  assert(await combined.isDisabled());
  assert.doesNotMatch(await state.innerText(), /已保存|保存失败/);
  await submit.evaluate(button => button.click());
  await combined.evaluate(button => button.click());
  assert.deepEqual(requests, []);
  await page.evaluate(() => {
    window.releaseSave();
    return window.lockDone;
  });
  await state.filter({hasText: "保存失败，请检查本机记录"}).waitFor();
  assert.equal(await page.evaluate(() => window.failedWrites), 1);
  assert.doesNotMatch(await state.innerText(), /已保存/);
  assert(await submit.isEnabled());
  assert(await combined.isEnabled());
  assert.equal(await page.evaluate(() => localStorage.getItem(storageKey)), null);
  assert.deepEqual(requests, []);
  await combined.click();
  await state.filter({hasText: /保存失败.*未发送/}).waitFor();
  assert.equal(await page.evaluate(() => window.failedWrites), 2);
  assert.match(await page.innerText("#search-state"), /保存失败.*未发送/);
  assert.doesNotMatch(await state.innerText(), /已保存/);
  assert(await submit.isEnabled());
  assert(await combined.isEnabled());
  assert.equal(await page.locator("#collection details").count(), 0);
  assert.deepEqual(requests, []);
  await page.evaluate(() => window.restoreWrites());
  await combined.dblclick({delay: 75});
  await page.locator("#collection details").first().waitFor();
  assert.deepEqual(requests, [{query: "二", start: "2025-01-01", end: "2025-01-03"}]);
  await page.reload();
  await page.click("#saved-topics button");
  assert.equal(await page.locator("#collection details").count(), 1);
  assert.match(await page.innerText("#search-state"), /已保存 v1/);
  await page.context().close();
}

// Same synthetic journey on both bundles. Count action clicks separately from text entry.
async function checkJourney(browser, width, baseline = false) {
  const {page, requests} = await open(browser, width, width === 360 ? "dark" : "light");
  const topic = "睡眠与记忆及甲项";
  const query = '("sleep"[tiab] OR "slumber"[tiab]) AND "memory"[tiab]';
  const start = "2025-01-01", end = "2025-01-03";
  const concepts = [
    {role: "core", source: "睡眠", terms: ["sleep", "slumber"], reason: "核心"},
    {role: "core", source: "记忆", terms: ["memory"], reason: "核心"},
    {role: "uncertain", source: "甲项", terms: ["alpha"], reason: "歧义"}
  ];
  let generations = 0;
  await page.route("**/api/pubmed/suggest", route => {
    generations++;
    return route.fulfill({json: {state: "clarify", concepts, candidates: [], unresolved: ["请确认甲项"]}});
  });
  responses.set(query, result(Array.from({length: 20}, (_, i) =>
    ({...records[1], pmid: String(900112000 + i), title: "样例 " + i}))));
  await page.click("#create-topic");
  await page.fill("#topic-name", topic);
  await page.click("#generate");
  await page.getByText(/请确认甲项/).waitFor();
  const draft = page.locator("#topic-query");
  assert.equal(await draft.inputValue(), "");
  if (baseline) {
    await draft.fill(query);
  } else {
    await page.click("#date-all");
    const boxes = page.locator("#suggestions input");
    assert.equal(await boxes.count(), 2);
    const apply = page.getByRole("button", {name: /填入部分草稿/});
    assert(await apply.isDisabled());
    await boxes.first().check();
    await boxes.last().check();
    assert.equal(await draft.inputValue(), "");
    await apply.click();
    assert.equal(await draft.inputValue(), query);
    assert.match(await page.innerText("#date-preview"), /不限日期/);
    assert.match(await page.innerText("#query-count"), /部分草稿/);
    assert.equal(await page.inputValue("#topic-name"), topic);
    assert(await page.getByText(/请确认甲项/).isVisible());
  }
  await page.fill("#topic-start", start);
  await page.fill("#topic-end", end);
  assert.equal(await page.innerText("#query-preview"), query);
  if (baseline) await saveTopic(page);
  assert.equal(requests.length, 0);
  await page.click(baseline ? "#editor .primary" : "#save-search");
  const history = page.locator("#collection details");
  await history.first().waitFor();
  assert.deepEqual(requests, [{query, start, end}]);
  await page.click("#editor .primary");
  await history.nth(1).waitFor();
  assert.equal(generations, 1);
  assert.deepEqual(requests, [{query, start, end}, {query, start, end}]);
  assert.match(await page.innerText("#collection"), /实取 40 条 · 唯一待筛 20 篇/);
  const all = page.locator("#collection > .exports");
  const preceding = await all.evaluate(el => [...document.querySelectorAll("#editor li")]
    .filter(row => row.getBoundingClientRect().top < el.getBoundingClientRect().top).length);
  assert.equal(preceding, baseline ? 20 : 0);
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  const log = await csv(all, "检索记录");
  const papers = await csv(all, "待筛题录");
  assert.equal(log.length, 2);
  assert.equal(papers.length, 20);
  assert.notEqual(log[0].batch_id, log[1].batch_id);
  for (const paper of papers) assert.equal(paper.batch_ids, log.map(row => row.batch_id).join("|"));
  for (const [index, row] of log.entries()) {
    assert.deepEqual([row.version, row.query, row.start, row.end, row.date_basis], ["1", query, start, end, "crdt"]);
    const batch = history.nth(1 - index);
    await batch.locator("summary").click();
    assert.deepEqual(await csv(batch, "检索记录"), [row]);
    assert.deepEqual(await csv(batch, "待筛题录"), papers.map(p => ({...p, batch_ids: row.batch_id, ...(baseline ? {} : {date_basis: row.date_basis, start, end})})));
  }
  await page.reload();
  await page.click("#saved-topics button");
  assert.equal(await draft.inputValue(), query);
  assert.match(await page.innerText("#search-state"), /已保存 v1/);
  assert.deepEqual(await csv(all, "检索记录"), log);
  assert.equal(requests.length, 2);
  console.log({width, baseline, generations, searches: requests.length, preceding});
  await page.context().close();
}

async function checkCalendar(browser, width) {
  const east = width === 360;
  const {page, requests} = await open(browser, width, east ? "dark" : "light", null,
    east ? "Asia/Hong_Kong" : "America/Los_Angeles");
  const setTime = date => page.clock.setFixedTime(new Date(date));
  async function range(start, end) {
    assert.equal(await page.inputValue("#topic-start"), start);
    assert.equal(await page.inputValue("#topic-end"), end);
    assert.equal(await page.innerText("#date-preview"),
      "PubMed 建档日 · " + (start ? start + " 至 " + end : "不限日期"));
  }
  await setTime("2026-12-16T12:00:00Z");
  await page.click("#create-topic");
  await page.click("#manual");
  await range("2024-12-16", "2026-12-16");
  await page.fill("#topic-query", "二");
  await page.click("#save-search");
  await page.locator("#collection details").waitFor();
  assert.deepEqual(requests, [{query: "二", start: "2024-12-16", end: "2026-12-16"}]);
  await setTime("2024-02-29T12:00:00Z");
  await page.reload();
  await page.click("#saved-topics button");
  await range("2024-12-16", "2026-12-16");
  await page.focus("#date-recent");
  await page.keyboard.press("Enter");
  await range("2022-02-28", "2024-02-29");
  await page.fill("#topic-start", "2025-01-01");
  await page.click("#editor .primary");
  assert.match(await page.innerText("#search-state"), /先后顺序/);
  await page.click("#date-all");
  await saveTopic(page);
  await setTime("2026-12-31T17:00:00Z");
  await page.reload();
  await page.click("#saved-topics button");
  await range("", "");
  await page.click("#editor .primary");
  await page.locator("#collection details").nth(1).waitFor();
  assert.deepEqual(requests[1], {query: "二", start: "", end: ""});
  const all = page.locator("#collection > .exports");
  const log = await csv(all, "检索记录");
  for (const row of await csv(all, "待筛题录")) {
    for (const key of ["date_basis", "start", "end"]) assert.equal(row[key], log.map(b => b[key]).join("|"));
  }
  await page.click("#create-topic");
  await page.click("#manual");
  if (east) await range("2025-01-01", "2027-01-01");
  else await range("2024-12-31", "2026-12-31");
  assert.equal(requests.length, 2);
  await page.context().close();
}

async function checkZotero(browser, width) {
  const {page, requests} = await open(browser, width, width === 360 ? "dark" : "light");
  const calls = [], searches = [];
  let account = "A" + width, connected = false, enabled = false, state = "disconnected";
  const choice = "ref-" + width;
  const sync = {state: "partial", created: 1, reused: 0, review: 0, failed: 1, retryable: 1};
  const complete = {...sync, state: "complete", reused: 1, failed: 0, retryable: 0};
  await page.route("**/index.html", route => route.fulfill({contentType: "text/html",
    body: fs.readFileSync(path.join(directory, "index.html"), "utf8").replace("<html ", '<html data-zotero="1" ')}));
  await page.context().route("https://www.zotero.org/oauth/authorize?oauth_token=mock", route => route.fulfill({body: "Synthetic"}));
  await page.route("**/api/**", route => {
    const req = route.request();
    const path = req.url().slice(root.length);
    if (path === "api/pubmed/search") return route.fallback();
    assert.equal(req.method(), "POST");
    const body = req.postDataJSON();
    calls.push({path, body});
    const reply = json => route.fulfill({json});
    switch (path) {
      case "api/zotero/connect": return reply({authorize_url: "https://www.zotero.org/oauth/authorize?oauth_token=mock"});
      case "api/zotero/connection":
        assert.deepEqual(Object.keys(body), ["topic_id"]);
        return reply({connected, state, account, connection_id: account + "-binding",
          collections: [{ref: choice, name: "已有分类"}]});
      case "api/zotero/preview":
        assert.deepEqual(Object.keys(body), ["topic_id"]);
        return reply({enabled, connection_id: account + "-binding", collection: "待筛" + width, preview_id: "preview-" + width});
      case "api/zotero/settings":
        enabled = body.enabled;
        return reply({});
      case "api/zotero/disconnect":
        state = "disconnected";
        connected = enabled = false;
        return reply({});
      case "api/pubmed/search-sync":
        searches.push(body);
        return reply({...result(records.slice(0, 2)), sync});
      case "api/zotero/status":
      case "api/zotero/retry":
        assert.deepEqual(body, {request_id: searches[0].request_id});
        return reply({sync: complete});
      default: throw new Error("Unexpected API");
    }
  });
  await page.reload();
  await page.click("#create-topic");
  await page.click("#z-settings summary");
  const status = text => page.locator("#z-status").filter({hasText: text}).waitFor();
  await status("未连接");
  await page.click("#manual");
  await page.fill("#topic-name", "本机课题");
  await page.fill("#topic-query", "二");
  await saveTopic(page);
  await page.click("#editor .primary");
  await page.locator("#collection details").waitFor();
  for (const value of ["cancelled", "error", "connected"]) {
    const [popup] = await Promise.all([page.context().waitForEvent("page"), page.click("#z-connect")]);
    await popup.waitForURL("https://www.zotero.org/oauth/authorize?oauth_token=mock");
    await popup.close();
    state = value;
    connected = value === "connected";
    await page.click("#z-refresh");
    await status(connected ? account : value === "error" ? "授权失败" : "已取消");
  }
  await page.selectOption("#z-choice", choice);
  await page.click("#z-enable");
  await status("已开启");
  const topic_id = calls[0].body.topic_id;
  assert.deepEqual(calls.find(c => c.path.endsWith("/settings")).body,
    {topic_id, connection_id: account + "-binding", collection_ref: choice, enabled: true});
  await page.click("#z-disable");
  await status("未开启");
  await page.fill("#z-alias", "待筛" + width);
  await page.click("#z-enable");
  await status("已开启");
  assert.equal(calls.findLast(c => c.path.endsWith("/settings")).body.alias, "待筛" + width);
  assert.match(await page.innerText("#z-target"), new RegExp(account + " · 待筛" + width));
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.check("#z-only");
  await page.click("#editor .primary");
  await page.locator("#collection details").nth(1).waitFor();
  assert.equal(requests.length, 2);
  assert.equal(searches.length, 0);
  await page.uncheck("#z-only");
  await page.locator("#editor .primary").dblclick();
  await page.locator("#z-receipt").filter({hasText: /新建 1.*失败 1/}).waitFor();
  assert.match(await page.innerText("#search-state"), /实取 2/);
  assert.equal(searches.length, 1);
  const {request_id} = searches[0];
  assert.match(request_id, /^[a-f0-9-]{36}$/);
  assert.deepEqual(searches[0], {...requests[0], topic_id, request_id, preview_id: "preview-" + width});
  await page.getByRole("button", {name: "重试失败项"}).click();
  await page.locator("#z-receipt").filter({hasText: /复用 1/}).waitFor();
  await page.reload();
  await page.click("#saved-topics button");
  await page.click("#z-settings summary");
  await status("已开启");
  await page.locator("#z-receipt button").click();
  await page.locator("#z-receipt").filter({hasText: /复用 1/}).waitFor();
  assert.equal(searches.length, 1);
  for (const value of ["expired", "revoked"]) {
    connected = enabled = false;
    state = value;
    await page.click("#z-refresh");
    await status(value === "expired" ? "过期" : "撤销");
    assert.equal(await page.innerText("#z-receipt"), "");
    await page.click("#editor .primary");
    await page.locator("#editor .primary:enabled").waitFor();
  }
  connected = true;
  account = "B" + width;
  await page.click("#z-refresh");
  await status(account);
  assert.equal(await page.locator(".sync-result").count(), 0);
  await page.selectOption("#z-choice", choice);
  await page.click("#z-enable");
  await status("已开启");
  assert.equal(await page.locator(".sync-result").count(), 0);
  await page.click("#z-disconnect");
  await status("未连接");
  assert.equal(searches.length, 1);
  assert.equal(requests.length, 4);
  assert.equal(calls.filter(c => c.path.endsWith("/retry")).length, 1);
  const before = await page.evaluate(() => JSON.stringify(localStorage));
  assert.doesNotMatch(before, /preview-|已有分类|待筛/);
  connected = enabled = true;
  await page.click("#create-topic");
  await page.click("#manual");
  await page.fill("#topic-query", "one-off");
  await page.locator("#z-target").filter({hasText: "待筛" + width}).waitFor();
  await page.click("#editor .primary");
  await page.locator("#z-receipt").filter({hasText: /新建 1.*失败 1/}).waitFor();
  assert.equal(searches.length, 2);
  assert.equal(await page.evaluate(() => JSON.stringify(localStorage)), before);
  await page.context().close();
}

(async () => {
  const browser = await chromium.launch();
  try {
    console.log("Chromium", browser.version());
    if (!integrated) {
      const baseline = process.argv[3] === "--baseline";
      for (const width of [1440, 360]) await checkJourney(browser, width, baseline);
      assert.deepEqual(errors, []);
      if (baseline) return;
      for (const width of [1440, 360]) {
        await checkCalendar(browser, width);
        await checkZotero(browser, width);
        console.log("Calendar + Zotero", width, "passed");
        await checkPartialScope(browser, width);
        await checkConsent(browser, width);
      }
    }
    if (integrated && process.argv[4] === "--inference") {
      await checkTermScope(browser);
      await checkInference(browser, 1280, "light");
      await checkInference(browser, 360, "dark");
    }
    if (integrated) await checkBoundaries(browser);
    for (const scheme of ["light", "dark"]) {
      for (const width of [1280, 360]) {
        if (!integrated) await checkAgent(browser, width, scheme);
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
        await page.locator("[role=status]").filter({hasText: "已清除本机实查记录"}).waitFor();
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
