// The only intercepted navigation is the synthetic provider consent page.
const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const root = process.argv[2];
assert.match(root, /^http:\/\/127\.0\.0\.1:\d+\/$/);

async function visitor(browser, width, user) {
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
  await page.click("#save-topic");
  await page.click("#z-settings summary");
  const status = text => page.locator("#z-status").filter({hasText: text}).waitFor();
  await status("未连接");
  for (consent of ["cancel", "invalid", "ok"]) {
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
