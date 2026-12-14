// Optional offline browser exercise. Start a disposable reader on loopback.
const { chromium } = require(process.env.PLAYWRIGHT_CORE || "playwright-core");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const assert = require("node:assert/strict");

const fixture = `
from inbox.test_citation_graph import fixture, InboxServer, Store, TemporaryDirectory, Path
from inbox.test_zotero import run_server
from contextlib import ExitStack

with TemporaryDirectory() as folder, ExitStack() as cleanup:
    ports = []
    for partial in (False, True):
        store = fixture(Path(folder) / f"{partial}.db")
        if partial:
            with store.connection(write=True) as db:
                db.execute("UPDATE citation_task SET state='truncated' WHERE run_id=3 AND source='openalex'")
        reader = InboxServer(0, Store(store.path, read_only=True), None, read_only_topic=1)
        cleanup.callback(run_server(reader))
        ports.append(reader.server_port)
    print(*ports, flush=True)
    input()
`;

async function exercise(browser, bases, width, colorScheme) {
  const page = await browser.newPage({viewport: {width, height: 900}, colorScheme});
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("response", response => { if (!response.ok()) errors.push(response.status()); });
  await page.route("**/*", route => {
    const request = route.request();
    if (request.method() === "GET" && bases.includes(new URL(request.url()).origin))
      return route.continue();
    errors.push(request.method());
    return route.abort();
  });
  async function check(name, count) {
    assert.equal(await page.locator("#edges + ol li").count(), count);
    assert.equal(await page.locator(".fan a").count(), count);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.ok(!(await page.innerText("body")).includes("violet"));
    if (process.env.GRAPH_OUTPUT)
      await page.screenshot({path: process.env.GRAPH_OUTPUT + "/" + width + "-" + colorScheme + "-" + name + ".png",
                             fullPage: true});
  }
  await page.goto(bases[0] + "/");
  await page.locator('.seeds a[href^="/graph?"]').first().click();
  await page.waitForURL("**/graph?*");
  await check("latest", 3);
  await page.selectOption("[name=at]", "2026-05-01 12:00:00");
  await page.click(".graph button");
  await check("baseline", 2);
  assert.ok(!(await page.innerText("body")).includes("jade"));
  const entry = page.locator("#edges + ol a").filter({hasText: "cobalt"});
  await entry.focus();
  await page.keyboard.press("Enter");
  await page.waitForSelector("#evidence");
  assert.equal(await page.locator("#evidence li").count(), 2);
  await check("detail", 2);
  const detail = page.url();
  await page.locator("#evidence a").first().click();
  await page.waitForURL(/#work-\d+$/);
  assert.match(await page.innerText(new URL(page.url()).hash), /Citing cobalt/);
  await page.goto(detail);
  await page.locator(".fan a").filter({hasText: "amber"}).click();
  await page.waitForSelector("#evidence");
  assert.equal(await page.locator("#evidence li").count(), 1);
  await page.selectOption("[name=direction]", "backward");
  await page.selectOption("[name=year]", "2020");
  await page.click(".graph button");
  await check("filtered", 1);
  await page.selectOption("[name=at]", "latest");
  await page.selectOption("[name=direction]", "all");
  await page.click(".graph button");
  await page.selectOption("[name=year]", "2025");
  await page.selectOption("[name=direction]", "backward");
  await page.click(".graph button");
  await check("empty", 0);
  await page.goto(bases[1] + "/graph?topic=1&seed=1");
  await page.locator(".graph details").last().locator("summary").click();
  assert.match(await page.innerText("main"), /截断/);
  await check("partial", 3);
  assert.deepEqual(errors, []);
  await page.close();
  console.log(width, colorScheme, "OK");
}

async function main() {
  const server = spawn("python3", ["-B", "-c", fixture], {stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(server, "exit");
  let browser;
  try {
    const [data] = await Promise.race([once(server.stdout, "data"), exit]);
    const bases = data.toString().trim().split(" ").map(port => "http://127.0.0.1:" + port);
    browser = await chromium.launch({executablePath: process.env.CHROMIUM});
    console.log(browser.version());
    for (const width of [1280, 360])
      for (const scheme of ["light", "dark"]) await exercise(browser, bases, width, scheme);
  } finally {
    server.stdin.end("\n");
    if (browser) await browser.close();
    assert.equal((await exit)[0], 0);
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
