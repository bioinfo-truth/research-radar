// The only intercepted navigation is the synthetic provider consent page.
const fs = require("node:fs");
const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const root = process.argv[2];
assert.match(root, /^http:\/\/127\.0\.0\.1:\d+\/$/);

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

// Corrupt only the response to the browser, after the real application
// has handled the confirmation. Each case has its own session and library.
async function responseCase(page, scenario, once) {
  const failed = scenario === "upstream";
  const uncertain = !failed && scenario !== "control";
  const confirmations = [], checks = [], retries = [];
  page.on("request", request => {
    const path = new URL(request.url()).pathname;
    if (path.endsWith("/search-sync") || path.endsWith("/search")) confirmations.push(request.postDataJSON());
    if (path.endsWith("/status")) checks.push(request.postDataJSON());
    if (path.endsWith("/retry")) retries.push(request.postDataJSON());
  });
  await page.route("**/api/pubmed/search-sync", async route => {
    const response = await route.fetch();
    const data = await response.json();
    assert.equal(response.status(), failed ? 504 : 200);
    assert.equal(data.fetched_count, failed ? 0 : 2);
    if (scenario === "gateway") return route.fulfill({status: 504, body: "Gateway Timeout"});
    if (scenario === "truncated") return route.fulfill({status: 200, contentType: "application/json",
      body: JSON.stringify(data).slice(0, -10)});
    if (scenario === "aborted") return route.abort("connectionclosed");
    return route.fulfill({response});
  }, {times: 1});

  const history = page.locator("#collection details");
  const exports = page.locator("#collection > .exports");
  const receipt = page.locator("#z-receipt");
  async function batches() {
    const stored = await page.evaluate(() => localStorage.getItem("research-radar-guest-pubmed-v1"));
    if (!once) return JSON.parse(stored).searches[0].batches;
    assert.equal(stored, null);
    assert.equal(await page.evaluate(() => sessionStorage.length), 0);
    return page.evaluate(() => current.batches);
  }
  async function reopen() {
    await page.reload();
    await page.click("#saved-topics button");
    await page.locator("#z-target").filter({hasText: "待筛11"}).waitFor();
  }
  assert.equal((await page.innerText("#editor .primary")).includes("只查一次"), once);
  await page.click("#editor .primary");
  await page.waitForSelector("#editor .primary:enabled");
  const [initial] = await batches();
  assert.equal(initial.request_id, confirmations[0].request_id);
  const id = initial.batch_id;
  async function inspect(pending) {
    const rows = await batches();
    assert.equal(rows.length, 1);
    const [batch] = rows;
    assert.equal(batch.batch_id, id);
    assert.equal(batch.request_id, initial.request_id);
    assert.equal(!!batch.awaitingResponse, pending);
    assert.equal(batch.state, pending ? "incomplete" : failed ? "failed" : "complete");
    assert.equal(batch.fetched_count, pending ? undefined : failed ? 0 : 2);
    const expected = pending ? /待核/ : failed ? /检索超时.*实取 0/ : /实取 2/;
    assert.match(await page.innerText("#search-state"), expected);
    assert.equal(await history.count(), 1);
    assert.match(await history.locator("summary").innerText(), expected);
    assert.match(await receipt.innerText(), pending ? /实取 未知/ : failed ? /实取 0/ : /实取 2/);
    const log = await csv(exports, "检索记录");
    assert.equal(log.length, 1);
    assert.equal(log[0].batch_id, id);
    assert.equal(log[0].state, batch.state);
    if (pending) assert.match(await page.innerText("#collection"), /1 轮待核/);
    assert.equal(log[0].fetched_count, String(batch.fetched_count ?? ""));
    if (pending || failed) {
      assert.equal(await exports.getByText("下载待筛题录 CSV").count(), 0);
      return;
    }
    const papers = await csv(exports, "待筛题录");
    assert.deepEqual(papers.map(p => [p.pmid, p.title, p.batch_ids]),
      [["101", "Paper 101", id], ["102", "Paper 102", id]]);
    for (const pmid of ["101", "102"]) {
      assert((await history.textContent()).includes("Paper " + pmid));
      assert((await page.innerText("#round")).includes("Paper " + pmid));
    }
  }
  await inspect(uncertain);
  if (!once) {
    await reopen();
    await inspect(uncertain);
  }
  if (scenario === "aborted") {
    // Exercise the poll after recovery, even when the synthetic worker
    // has already finished by the time the browser reopens the topic.
    await page.route("**/api/zotero/status", async route => {
      const data = await (await route.fetch()).json();
      data.sync = {...data.sync, state: "pending", created: 0};
      await route.fulfill({json: data});
    }, {times: 1});
  }
  for (const recover of [uncertain, false]) {
    const start = checks.length;
    await Promise.all([page.waitForResponse("**/api/zotero/status"),
      receipt.getByText("核验批次状态").click()]);
    const expected = failed ? /实取 0.*新建 0/ : /实取 2.*新建 2/;
    await receipt.filter({hasText: expected}).waitFor();
    assert.match(await history.locator(".sync-result").textContent(), expected);
    assert.deepEqual(checks[start], {request_id: initial.request_id, ...(recover ? {recover: true} : {})});
    await inspect(false);
    if (!once) await reopen();
  }
  if (once) {
    await page.reload();
    assert.equal(await page.locator("#saved-topics button").count(), 0);
    assert.equal(await history.count(), 0);
    assert.equal(await page.evaluate(() => localStorage.getItem("research-radar-guest-pubmed-v1")), null);
  } else await inspect(false);
  assert.equal(confirmations.length, 1);
  assert.equal(retries.length, 0);
}

async function recovery(page, searches) {
  const open = async tab => {
    await tab.goto(root);
    await tab.click("#saved-topics button");
    await tab.locator("#z-target").filter({hasText: "待筛11"}).waitFor();
  };
  const history = tab => tab.evaluate(() =>
    JSON.parse(localStorage.getItem("research-radar-guest-pubmed-v1")).searches[0].batches);
  const confirm = tab => tab.click("#editor .primary");
  const receipt = text => page.locator("#z-receipt").filter({hasText: text}).waitFor();
  const verify = () => page.getByRole("button", {name: "核验批次状态", exact: true}).first().click();
  async function holdRefresh() {
    const gate = Promise.withResolvers();
    const started = Promise.withResolvers();
    await page.route("**/api/zotero/connection", async route => {
      started.resolve();
      await gate.promise;
      await route.continue().catch(() => {});
    }, {times: 1});
    await confirm(page);
    await started.promise;
    return gate.resolve;
  }

  // Lose the page while the post-search connection check is still pending.
  const release = await holdRefresh();
  assert.equal((await history(page))[0].fetched_count, 2);
  await page.reload();
  release();
  await open(page);
  await verify();
  await receipt("可重试 1");
  await page.locator("#z-receipt").getByText("重试失败项").click();
  await receipt("新建 2");
  assert.equal(searches.length, 1);

  const sibling = await page.context().newPage();
  sibling.setDefaultTimeout(6000);
  await open(sibling);
  const finish = await holdRefresh();
  await confirm(sibling);
  await sibling.locator("#z-receipt").filter({hasText: "复用 2"}).waitFor();
  finish();
  await page.waitForSelector("#editor .primary:enabled");
  await sibling.close();
  await open(page);
  const batches = await history(page);
  assert.equal(batches.length, 3);
  assert.equal(new Set(batches.map(b => b.batch_id)).size, 3);
  assert.deepEqual(batches.map(b => b.request_id), searches.map(b => b.request_id));
  for (const [index, batch] of batches.entries()) {
    const row = page.locator("#collection details").filter({hasText: batch.batch_id});
    await row.locator("summary").click();
    await row.getByText("核验批次状态").click();
    await row.locator(".sync-result").filter({hasText: index ? "复用 2" : "新建 2"}).waitFor();
  }
  const exports = page.locator("#collection > .exports");
  const log = await csv(exports, "检索记录");
  const ids = batches.map(batch => batch.batch_id);
  assert.deepEqual(log.map(row => row.batch_id), ids);
  const papers = await csv(exports, "待筛题录");
  assert.deepEqual(papers.map(row => row.batch_ids), [ids.join("|"), ids.join("|")]);

  // Drop the actual search response after the server has accepted it.
  const held = Promise.withResolvers();
  await page.route("**/api/pubmed/search-sync", async route => {
    await route.fetch();
    held.resolve();
  }, {times: 1});
  await confirm(page);
  await held.promise;
  await open(page);
  assert.equal((await history(page)).at(-1).awaitingResponse, true);
  await verify();
  await receipt("复用 2");
  assert.equal((await history(page)).at(-1).fetched_count, 2);

  await page.fill("#topic-query", "revoke");
  await confirm(page);
  await page.waitForSelector("#editor .primary:enabled");
  await receipt("同步结果待核");
  assert.match(await page.innerText("#search-state"), /实取 2/);
  assert.equal(await page.locator("#z-receipt button").count(), 0);
}

async function visitor(browser, width, user) {
  const recovering = !!process.argv[3];
  const once = process.argv[5] === "--once";
  const context = await browser.newContext({viewport: {width, height: 850},
    timezoneId: "Asia/Hong_Kong", serviceWorkers: "block"});
  let consent, searches = [];
  await context.route("**/*", route => {
    const url = new URL(route.request().url());
    if (url.href.startsWith(root)) {
      if (url.pathname === "/api/pubmed/search-sync") searches.push(route.request().postDataJSON());
      return route.continue();
    }
    if (url.origin !== "https://www.zotero.org" || url.pathname !== "/oauth/authorize") return route.abort();
    const token = url.searchParams.get("oauth_token");
    assert.match(token, /^[a-f0-9]{32}$/);
    const callback = root + "api/zotero/callback?oauth_token=" + token +
      (consent === "cancel" ? "" : "&oauth_verifier=" + consent);
    return route.fulfill({contentType: "text/html", body: '<a href="' + callback + '">Continue</a>'});
  });
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  page.on("dialog", dialog => dialog.accept());
  await page.clock.setFixedTime(new Date("2024-02-29T12:00:00Z"));
  await page.goto(root);
  await page.click("#create-topic");
  await page.click("#manual");
  await page.fill("#topic-name", "private-local");
  await page.fill("#topic-query", "seventeen");
  if (!once) {
    await page.click("#save-topic");
    const state = page.locator("#editor:has(.primary:enabled) #search-state");
    await state.filter({hasText: /^(已保存 v\d+|.*保存失败)/}).waitFor();
    const message = await state.innerText();
    assert.doesNotMatch(message, /保存失败/);
    assert.match(message, /^已保存 v\d+/);
  }
  await page.click("#z-settings summary");
  const status = text => page.locator("#z-status").filter({hasText: text}).waitFor();
  await status("未连接");
  for (consent of recovering ? ["ok"] : ["cancel", "invalid", "ok"]) {
    const [popup] = await Promise.all([context.waitForEvent("page"), page.click("#z-connect")]);
    await popup.locator("a").click({timeout: 5000});
    await popup.waitForURL(root + "#zotero-" + (consent === "ok" ? "connected" : "error"), {timeout: 5000});
    await popup.close();
    await page.click("#z-refresh");
    await status(consent === "ok" ? "Visitor" + user : "未连接");
  }
  await page.fill("#z-alias", "待筛" + user);
  await page.click("#z-enable");
  await status("已开启");
  assert.match(await page.innerText("#z-target"), new RegExp("待筛" + user));
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  if (process.argv[4]) return responseCase(page, process.argv[4], once);
  if (recovering) return recovery(page, searches);
  await page.check("#z-only");
  await page.click("#editor .primary");
  await page.locator("#collection details").waitFor();
  assert.equal(searches.length, 0);
  await page.uncheck("#z-only");
  const receipt = text => page.locator("#z-receipt").filter({hasText: text}).waitFor();
  for (const text of ["新建 17", "复用 17"]) {
    await page.locator("#editor .primary").dblclick();
    await receipt(text);
    assert.match(await page.innerText("#search-state"), /实取 17/);
  }
  assert.equal(searches.length, 2);
  assert.notEqual(searches[0].request_id, searches[1].request_id);
  await page.reload();
  await page.click("#saved-topics button");
  await page.click("#z-settings summary");
  await status("已开启");
  await page.click("#z-receipt button");
  await receipt("复用 17");
  await page.click("#z-disable");
  await status("未开启");
  assert.equal(await page.locator("#z-choice option").count(), 2);
  await page.selectOption("#z-choice", {index: 1});
  await page.click("#z-enable");
  await status("已开启");
  return {page, status, id: searches[0].request_id};
}

(async () => {
  const browser = await chromium.launch();
  try {
    if (process.argv[3]) return await visitor(browser, Number(process.argv[3]), "11");
    const a = await visitor(browser, 1280, "11");
    const b = await visitor(browser, 360, "22");
    for (const [owner, other] of [[a,b], [b,a]]) {
      for (const action of ["status", "retry"]) {
        assert.equal(await owner.page.evaluate(async ({action, id}) => (await fetch("/api/zotero/" + action,
          {method: "POST", headers: {"Content-Type": "application/json"},
           body: JSON.stringify({request_id: id})})).status, {action, id: other.id}), 403);
      }
      if (owner === a) {
        // Signal a provider-side revocation through the synthetic transport.
        await owner.page.check("#z-only");
        await owner.page.fill("#topic-query", "simulate-revocation");
        await owner.page.click("#editor .primary");
        await owner.page.locator("#collection details").nth(3).waitFor();
        await owner.page.click("#z-refresh");
        await owner.status("未连接");
        const [popup] = await Promise.all([owner.page.context().waitForEvent("page"),
          owner.page.click("#z-connect")]);
        await popup.locator("a").click({timeout: 5000});
        await popup.waitForURL(root + "#zotero-connected", {timeout: 5000});
        await popup.close();
        await owner.page.click("#z-refresh");
        await owner.status("Visitor33");
        await owner.status("未开启");
        assert.equal(await owner.page.locator(".sync-result").count(), 0);
        assert.equal(await owner.page.locator("#z-choice option").count(), 1);
      }
      await owner.page.click("#z-disconnect");
      await owner.status("未连接");
      assert.equal(await owner.page.locator(".sync-result").count(), 0);
    }
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
