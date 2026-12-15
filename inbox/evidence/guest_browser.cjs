// Serve the public allowlist from memory. No listener or network fallback.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");

const root = "https://guest.invalid/sample/";
const files = ["guest.js", "index.html", "style.css", "theme.js"];
const directory = process.argv[2];
assert.deepEqual(fs.readdirSync(directory).sort(), files);
const errors = [];

async function open(browser, width, colorScheme) {
  const page = await browser.newPage({viewport: {width, height: 800}, colorScheme,
                                      serviceWorkers: "block"});
  page.setDefaultTimeout(3000);
  const seen = new Set();
  page.on("pageerror", e => errors.push(e.message));
  page.on("console", m => { if (m.type() === "error") errors.push(m.text()); });
  await page.context().route("**/*", route => {
    const request = route.request();
    const file = files.find(f => request.url() === root + f);
    if (!file || request.method() !== "GET") {
      errors.push(request.method() + " " + request.url());
      return route.abort();
    }
    seen.add(file);
    return route.fulfill({path: path.join(directory, file)});
  });
  await page.goto(root + "index.html");
  assert.deepEqual([...seen].sort(), files);
  return page;
}

async function layout(page) {
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
}

async function initial(page) {
  await layout(page);
  assert.match(await page.innerText("aside"), /无真实采集/);
  assert.match(await page.innerText("#total"), /去重新增 3 篇/);
  assert.equal(await page.locator("#topics summary").filter({hasText: "新增 2 篇"}).count(), 2);
  assert.match(await page.innerText("#topics"), /失败[\s\S]*最近成功[\s\S]*成功/);
  assert.match(await page.innerText("#tracking"), /新增 0 篇/);
  assert.equal(await page.innerText("#count"), "0");
  assert.equal(await page.locator("#total li").count(), 3);
  assert.equal(await page.locator("#total li a").count(), 4);
}

async function sources(page) {
  await page.click("#total summary");
  for (const [paper, topic, row] of [["900000003", "A", 1], ["900000003", "B", 0],
                                     ["900000001", "A", 0]]) {
    const item = page.locator("#total li").filter({hasText: paper});
    await item.locator("a").filter({hasText: "课题 " + topic}).click();
    await page.waitForSelector("#detail h2");
    assert.equal(await page.innerText("#detail h2"), "合成课题 " + topic);
    const rows = page.locator("#detail li");
    assert.equal(await rows.count(), 2);
    assert.equal(await rows.filter({hasText: "本次查看"}).count(), 1);
    assert.match(await rows.nth(row).innerText(), new RegExp("本次查看.*" + paper));
    await layout(page);
    await page.click("#detail a");
  }
}

async function queries(page) {
  const topics = page.locator("#topics article");
  const values = ["fixture AND comparison", "fixture OR review"];
  const choose = i => topics.nth(i).locator("select").selectOption(values[i]);
  const save = i => topics.nth(i).locator("button").click();
  const tracking = page.locator("#tracking");
  assert.match(await topics.first().locator("form").innerText(),
               /清空课题 A 和关联关键论文 A 的检查记录，课题 B 不受影响/);
  assert.match(await topics.last().locator("form").innerText(), /仅清空课题 B 的检查记录/);
  for (const first of [0, 1]) {
    const other = 1 - first;
    await choose(0);
    await choose(1);
    await layout(page);
    await save(first);
    const pending = topics.nth(other);
    assert.equal(await pending.locator("select").inputValue(), values[other]);
    assert.match(await pending.innerText(), new RegExp("v" + (other + 1) + "[\\s\\S]*未保存"));
    assert.equal(await page.getByText("未保存", {exact: true}).count(), 1);
    for (const card of first ? [topics.last()] : [topics.first(), tracking]) {
      assert.match(await card.innerText(), /未检查[\s\S]*无记录/);
      assert.equal(await card.locator("a").count(), 0);
    }
    if (first) assert.match(await tracking.innerText(), /成功/);
    await pending.locator("dl a").last().click();
    await page.waitForSelector("#detail h2");
    assert.match(await page.innerText("#detail"), /成功/);
    assert.doesNotMatch(await page.innerText("#detail"), /本次查看/);
    await page.click("#detail a");
    await save(other);
    assert.match(await page.innerText("[role=status]"), /已保存/);
    await page.reload();
    for (const i of [0, 1]) {
      assert.equal(await topics.nth(i).locator("select").inputValue(), values[i]);
      assert.match(await topics.nth(i).innerText(), i === first ? /v3/ : /v4/);
    }
    assert.doesNotMatch(await page.innerText("#topics"), /未保存/);
    await page.click("#reset");
  }
  await choose(1);
  await page.click("#tracking button");
  assert.match(await topics.last().innerText(), /未保存/);
  await page.reload();
  assert.equal(await topics.last().locator("select").inputValue(), "fixture");
  await choose(0);
  await choose(1);
  await page.click("#reset");
  assert.doesNotMatch(await page.innerText("#topics"), /未保存/);
  for (const i of [0, 1]) assert.equal(await topics.nth(i).locator("select").inputValue(), "fixture");
}

async function exercise(page, name) {
  await initial(page);
  await sources(page);
  await queries(page);
  await initial(page);
  await page.click("#total summary");
  await layout(page);
  const shared = page.locator("#total li").filter({hasText: "900000003"}).locator("a");
  assert.equal(await shared.count(), 2);
  await shared.last().click();
  await page.waitForSelector("#detail h2");
  assert.equal(await page.innerText("#detail h2"), "合成课题 B");
  const old = page.url();
  await page.click("#detail a");
  await page.locator("#topics a").filter({hasText: "失败"}).click();
  await page.getByText(/此次未成功/).waitFor();
  await page.click("#detail a");
  await page.click("#tracking button");
  assert.match(await page.innerText("#tracking"), /已暂停/);
  await page.click("#tracking button");
  await page.reload();
  assert.match(await page.innerText("#tracking"), /已开启/);
  await page.click("#register summary");
  await page.fill("[name=name]", name);
  await page.fill("[name=start]", "2025-01-01");
  for (const [code, message] of [["abcd", /有效/], ["1234-5678", /校验/], ["12345679", /^$/],
                                 ["1234-5679", /已登记/], ["12345679", /已登记/]]) {
    await page.fill("[name=issn]", code);
    await page.click("#register button");
    assert.match(await page.textContent("#register p"), message);
    if (code === "12345679" && !await page.inputValue("[name=name]")) {
      await page.fill("[name=name]", "重复");
      await page.fill("[name=start]", "2025-01-01");
    }
  }
  assert.equal(await page.innerText("#count"), "1");
  assert.equal(await page.innerText("#journals h3"), name);
  assert.match(await page.innerText("#journals"), /未检查[\s\S]*新增未知/);
  await layout(page);
  await page.click("#journals button");
  await page.reload();
  assert.match(await page.innerText("#journals"), /已暂停/);
  await page.click("#journals button");
  assert.match(await page.innerText("#journals"), /已开启/);
  await page.locator("#topics select").last().selectOption({index: 1});
  await page.locator("#topics button").last().click();
  assert.match(await page.innerText("#total"), /去重新增未知/);
  assert.equal(await page.locator("#total li a").count(), 2);
  await page.goBack();
  await page.getByText(/此明细已失效/).waitFor();
  await page.goForward();
  await page.waitForSelector("#detail", {state: "hidden"});
  await page.goto(old);
  await page.getByText(/此明细已失效/).waitFor();
  await page.goBack();
  await page.waitForSelector("#detail", {state: "hidden"});
  await page.goForward();
  await page.getByText(/此明细已失效/).waitFor();
  await page.reload();
  assert.match(await page.innerText("#detail"), /已失效/);
  assert.equal(await page.locator("#topics select").last().inputValue(), "fixture AND comparison");
  await page.locator("#topics select").first().selectOption({index: 2});
  await page.locator("#topics button").first().click();
  assert.equal(await page.locator("article a, #total a").count(), 0);
  assert.match(await page.innerText("#tracking"), /新增未知/);
  return old;
}

(async () => {
  const browser = await chromium.launch();
  try {
    console.log("Chromium", browser.version());
    for (const scheme of ["light", "dark"]) {
      const pages = await Promise.all([1280, 360].map(width => open(browser, width, scheme)));
      const [a, b] = pages;
      const [old] = await Promise.all([exercise(a, "合成甲"), exercise(b, "<b>合成乙</b>")]);
      await a.click("#reset");
      await a.reload();
      await initial(a);
      await a.goto(old);
      await a.getByText(/此明细已失效/).waitFor();
      await b.reload();
      assert.equal(await b.innerText("#journals h3"), "<b>合成乙</b>");
      assert.equal(await b.locator("article a").count(), 0);
      await b.click("#reset");
      await initial(b);
      await Promise.all(pages.map(p => p.close()));
      assert.deepEqual(errors, []);
      console.log(scheme, "1280 + 360 passed");
    }
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e, errors); process.exitCode = 1; });
