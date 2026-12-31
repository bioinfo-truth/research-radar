// run.py supplies the production bundle verbatim. Each page has its own scope.
const logs = [];
let finished = false, failures = 0, assertions = 0;
const log = (...args) => logs.push(args.join(" "));
function check(value, label) {
  assertions++;
  log(value ? "PASS" : "FAIL", label);
  if (!value) failures++;
}
async function drain() {
  for (let i = 0; i < 40; ++i) await Promise.resolve();
}
const input = {name: "sample", query: "alpha", basis: "sample", start: "", end: ""};
const old = {...input, batch_id: "old", version: 1, limit: 10, unique_count: 0, state: "complete", items: [], hit_count: 0, fetched_count: 0};
const key = "research-radar-guest-pubmed-v1";
const result = id => ({source: "PubMed", state: "complete", hit_count: 0, fetched_count: 0,
  limit: 10, items: [], reason: id});
function node(id = "") {
  return {id, dataset: {}, parentElement: {}, classList: {toggle() {}}, isConnected: true,
    value: "", children: [], append(...xs) { this.children.push(...xs); },
    replaceChildren(...xs) { this.children = xs; }, focus() {}, setAttribute() {}, reset() {}};
}
function origin(locks = true, split = false) {
  let raw = JSON.stringify({searches: [{id: "T", saved: input, last: input, version: 1,
    savedVersion: 1, batches: [old]}]});
  let exclusive = Promise.resolve(), owner, serial = 0;
  const env = {requests: [], statuses: [], writes: 0, unlocked: 0,
    absent: () => raw === null,
    topic: () => JSON.parse(raw)?.searches[0],
    rows: () => env.topic()?.batches || [],
    clear() { raw = null; log("external clear"); },
    hold() { exclusive = new Promise(resolve => { env.release = resolve; }); }};
  const ids = () => env.rows().map(b => [b.batch_id, b.request_id, b.state, b.reason].join("/")).join(",");
  // A transaction becomes visible to the next holder only on completion.
  let revision, initialized = false;
  const indexedDB = {
    open() {
      const request = {};
      Promise.resolve().then(() => {
        if (env.openFail) return request.onerror();
        request.result = {
          createObjectStore(store) {
            if (store !== "clock") throw Error("wrong store");
            initialized = true;
          },
          close() {},
          transaction(store, mode) {
            if (!initialized || store !== "clock") throw Error("no store");
            const tx = {objectStore: () => ({
              get() {
                const read = {result: revision};
                Promise.resolve().then(() => {
                  log(owner, "marker read", String(revision));
                  tx.oncomplete();
                });
                return read;
              },
              put(value) {
                Promise.resolve().then(() => {
                  if (env.abort || mode !== "readwrite") return tx.onabort();
                  revision = value;
                  log(owner, "marker commit", String(value));
                  if (env.exitOnCommit === owner) {
                    // Renderer dies after the IDB commit. No JS continuation,
                    // no finally/rollback. The browser releases its Web Lock.
                    log(owner, "exit before localStorage removal");
                    pages.delete(owner);
                    owner = null;
                    env.exitOnCommit = null;
                    exclusive = Promise.resolve();
                    return;
                  }
                  tx.oncomplete();
                });
              }
            })};
            return tx;
          }
        };
        if (!initialized) request.onupgradeneeded();
        request.onsuccess();
      });
      return request;
    }
  };
  const pages = new Map(), timers = new Set();
  env.expire = () => {
    for (const timer of [...timers]) if (timer.ms < 60000) timer.fn();
  };
  env.snapshot = label => log(label, JSON.stringify({posts: env.requests.length, raw,
    revision, views: [...pages].map(([name, page]) => [name, page.raw, page.events.length])}));
  function publish(name, value) {
    raw = value;
    if (!split) return;
    for (const [id, page] of pages) {
      if (name === id) page.raw = value;
      else page.events.push(value);
    }
  }
  env.syncSnapshot = name => { pages.get(name).raw = raw; };
  env.deliver = name => {
    const page = pages.get(name);
    page.raw = raw;
    for (const newValue of page.events.splice(0)) {
      log(name, "deliver storage", String(newValue));
      for (const listener of [...page.listeners]) listener({key, newValue, storageArea:page.storage});
    }
  };
  env.resume = name => {
    const page = pages.get(name);
    page.raw = raw;
    page.resume({persisted:true});
  };
  env.page = (name, draft = false) => {
    const nodes = {}, select = s => s === "input:invalid" ? null : nodes[s] ||= node(s.slice(1));
    select("#guest-search").querySelector = select;
    select("form").querySelector = select;
    const page = {raw, events: [], listeners: new Set()};
    pages.set(name, page);
    const api = {
      indexedDB,
      draft, fixture: {...input},
      document: {querySelector: select, querySelectorAll: () => [], createElement: node,
        documentElement: {dataset: {}}},
      window: {
        addEventListener(type, listener) {
          if (type === "storage") page.listeners.add(listener);
          if (type === "pageshow") page.resume = listener;
        },
        removeEventListener(type, listener) { page.listeners.delete(listener); }
      }, confirm: () => true,
      crypto: {getRandomValues: a => a.fill(++serial), randomUUID: () => "req" + ++serial},
      AbortController: class { signal = {}; abort() { this.signal.aborted = true; } },
      AbortSignal: {timeout() {}}, setTimeout(fn, ms) {
        const timer = {fn, ms};
        timers.add(timer);
        return timer;
      },
      clearTimeout(timer) { timers.delete(timer); },
      navigator: !locks ? {} : {locks: {request(k, fn) {
        if (k !== key || env.deny) return Promise.reject(Error("denied"));
        log(name, "queue", k);
        const next = exclusive.then(async () => {
          owner = name;
          log(name, "enter");
          try { return await fn(); } finally { owner = null; log(name, "leave"); }
        });
        exclusive = next.catch(() => {});
        return next;
      }}},
      localStorage: page.storage = {
        getItem(k) {
          if (k !== key || env.readFail) throw Error("read");
          const snapshot = split ? page.raw : raw;
          if (split) log(name, "local", String(snapshot));
          log(name, "read", ids());
          // Pause A after capturing its snapshot. B can write now only without a lock.
          if (env.interrupt) {
            const start = env.interrupt;
            env.interrupt = null;
            start();
          }
          return snapshot;
        },
        setItem(k, value) {
          if (k !== key || env.fail) throw Error("quota");
          if (locks && owner !== name) env.unlocked++;
          env.writes++;
          if (!env.drop) publish(name, value);
          log(name, env.drop ? "dropped" : "write", ids());
        },
        removeItem() {
          if (locks && owner !== name) env.unlocked++;
          if (!split || page.raw !== null) publish(name, null);
          log(name, "remove");
        }
      },
      fetch(path, options) {
        const body = JSON.parse(options.body), id = body.request_id;
        log(name, "POST", path, JSON.stringify(body), "disk", ids());
        if (path === "/api/zotero/status") {
          env.statuses.push(body);
          return Promise.resolve({ok: true, json: async () => ({status: 200, response: result(id)})});
        }
        const matches = env.rows().filter(row => row.request_id === id);
        return new Promise(resolve => env.requests.push({id, name, path,
          batch: matches.length === 1 && matches[0].batch_id,
          reply(ok = true, response = result(id)) {
            log(name, "response", id, ok);
            resolve({status: ok ? 200 : 502, json: async () => ok ? response : null});
          }}));
      }
    };
    return Function(...Object.keys(api), product + `
      current = draft ? {id:"D", input:fixture, batches:[], version:0} :
        drafts.get("T") || drafts.values().next().value || null;
      if (current) {
        drafts.set(current.id, current);
        openTopic(current);
      }
      connection = {connection_id:"synthetic"};
      destination = {preview_id:"preview"};
      const event = {detail:1, preventDefault() {}};
      return {
        cleared: () => find("[role=status]").textContent === "已清除本机实查记录。",
        warning: () => find("#storage").textContent,
        empty: () => drafts.size === 0 && current === null,
        create() { find("#create-topic").onclick(); this.edit(); },
        edit() {
          find("#topic-query").value = "beta";
          searchForm.oninput({target:find("#topic-query")});
        },
        submit(save = false, sync = true) {
          onlySearch.checked = !sync;
          return (save ? find("#save-search") : searchForm.querySelector(".primary")).onclick(event);
        },
        save: () => find("#save-topic").onclick(),
        reset: () => find("#reset").onclick(),
        idle: () => !pending.size && (!current || !searchForm.querySelector(".primary").disabled),
        view: () => [find("#topic-query").value, find("#search-state").textContent,
          find("#save-search").hidden, find("#save-search").disabled],
        message: () => find("#search-state").textContent,
        rows: () => current.batches,
        recover(batch) {
          const root = document.createElement("div");
          renderReceipt(root, batch);
          return root.children[0].children[2].children[0].onclick(event);
        }
      };
    `)(...Object.values(api));
  };
  return env;
}
async function pair(mode) {
  const e = origin(), a = e.page("A"), b = e.page("B");
  const combined = mode === "mixed" || mode === "saveFirst";
  if (combined || mode === "save") b.edit();
  const second = () => mode === "save" ? b.save() : b.submit(combined);
  if (mode === "saveFirst") {
    e.interrupt = () => a.submit();
    second();
  } else {
    if (mode !== "serial") e.interrupt = second;
    a.submit();
  }
  await drain();
  if (mode === "serial") { second(); await drain(); }
  const r = e.requests, count = mode === "save" ? 1 : 2;
  check(r.length === count && new Set(r.map(x => x.name)).size === count, "one POST per confirmation");
  check(r.every(x => x.batch && x.id && x.path.endsWith("/search-sync")) &&
    new Set(r.map(x => x.batch)).size === count && new Set(r.map(x => x.id)).size === count,
    "independent IDs durable at dispatch");
  check(!e.unlocked, "all writes locked");
  const reload = e.page("reload"), rows = reload.rows();
  check(rows.length === count + 1 && r.every(x => rows.some(y => y.batch_id === x.batch &&
    y.request_id === x.id && y.awaitingResponse)), "reload before any response retains original pairs");
  check(JSON.stringify(rows[0]) === JSON.stringify(old), "existing history intact");
  if (combined || mode === "save") check(e.topic().saved.query === "beta", "edited query saved");
  if (mode === "save") return;
  for (const row of rows.filter(x => x.request_id)) await reload.recover(row);
  check(e.statuses.length === 2 && r.every(x => e.statuses.filter(s =>
    s.request_id === x.id && s.recover).length === 1), "recover each original ID once");
  const complete = () => e.rows().length === 3 && r.every(x => e.rows().some(y =>
    y.request_id === x.id && y.batch_id === x.batch && y.reason === x.id &&
    y.state === "complete" && !y.awaitingResponse));
  check(complete(), "status writeback matches both batches");
  r[1].reply(mode !== "mixed");
  await drain();
  r[0].reply(mode === "mixed");
  await drain();
  check(complete() && a.idle() && b.idle(), "reverse replies including lost response cannot downgrade");
}
async function run(label, test) {
  log("---", label);
  try { await test(); } catch (err) { failures++; log("ERROR", err, err.stack); }
}
(async () => {
  for (const mode of ["both", "mixed", "saveFirst", "serial", "save"]) await run("T1/T2 " + mode, () => pair(mode));
  for (const deliver of [true, false]) await run("ordinary reply after sibling save " + deliver, async () => {
    // Also cover writeback reading beta before the storage event is handled.
    const e = origin(true, true), a = e.page("A"), b = e.page("B");
    a.submit(false, false);
    await drain();
    check(e.requests.length === 1 && e.requests[0].path === "/api/pubmed/search", "ordinary pending");
    b.edit();
    await b.save();
    if (deliver) e.deliver("A");
    else e.syncSnapshot("A");
    const unsaved = ([query, message, hidden, disabled], busy) =>
      query === "alpha" && message.includes("条件未保存") && !hidden && disabled === busy;
    const saved = ([query, message, hidden, disabled]) =>
      query === "beta" && message.startsWith("已保存 v2") && hidden && !disabled;
    log("before reply", JSON.stringify([a.view(), b.view()]));
    if (deliver) check(unsaved(a.view(), true), "pending alpha is unsaved with disabled combined action");
    check(saved(b.view()), "beta saved on B");
    e.requests[0].reply();
    await drain();
    e.deliver("B");
    const fresh = e.page("reload");
    log("after reply", JSON.stringify([a.view(), b.view(), fresh.view(), e.rows().map(row => row.query)]));
    check(a.idle() && unsaved(a.view(), false), "alpha remains editable and can be saved");
    check(saved(b.view()) && saved(fresh.view()) && e.topic().saved.query === "beta", "beta survives reload");
    check([a, b, fresh].every(tab => tab.rows().length === 2 && tab.rows()[0].batch_id === "old" &&
      tab.rows()[1].query === "alpha" && tab.rows()[1].version === 1 &&
      tab.rows()[1].batch_id === e.rows()[1].batch_id && tab.rows()[1].state === "complete") &&
      e.requests.length === 1, "one original alpha response across pages");
    await a.save();
    check(e.topic().saved.query === "alpha" && e.topic().savedVersion === 3 &&
      e.requests.length === 1, "explicitly saving retained alpha advances past beta without searching");
  });
  await run("T2 reverse successes", async () => {
    const e = origin(), a = e.page("A"), b = e.page("B");
    e.interrupt = () => b.submit();
    a.submit(); await drain();
    const [first, second] = e.requests;
    second.reply(); await drain();
    check(e.rows().some(x => x.request_id === first.id && x.awaitingResponse) &&
      e.rows().some(x => x.request_id === second.id && x.state === "complete"), "second first");
    first.reply(); await drain();
    check(e.rows().length === 3 && e.requests.every(x => e.rows().some(y =>
      y.batch_id === x.batch && y.reason === x.id && y.state === "complete")), "both replies mapped");
  });
  await run("T2 interleaved", async () => {
    const e = origin(), a = e.page("A"), b = e.page("B");
    a.submit(); b.submit(); await drain();
    const page = e.page("reload");
    const [first, second] = e.requests;
    second.reply(); await drain();
    await page.recover(page.rows().find(x => x.request_id === first.id));
    first.reply(false); await drain();
    check(e.rows().length === 3 && e.requests.every(x => e.rows().some(y =>
      y.batch_id === x.batch && y.reason === x.id && y.state === "complete")), "reply/status/late failure");
  });
  for (const fault of ["fail", "drop", "readFail", "deny", "clear", "reset", "draftFail", "plainFail", "plainClear"]) {
    await run("T3 " + fault, async () => {
      const e = origin(), a = e.page("A", fault === "draftFail");
      a.edit();
      e.hold();
      const cleared = ["plainClear", "clear", "reset"].includes(fault);
      if (!cleared) e[fault.endsWith("Fail") && fault !== "readFail" ? "fail" : fault] = true;
      a.submit(!["drop", "plainFail", "plainClear"].includes(fault));
      if (cleared && fault !== "reset") e.clear();
      if (fault === "reset") a.reset();
      e.release(); await drain();
      check(!e.requests.length && a.idle(), "no dispatch, busy released");
      if (cleared) check(!e.rows().length && !e.writes, "no resurrection");
      if (fault !== "reset") check(a.message().includes("未发送"), "explicit failure " + a.message());
    });
  }
  await run("T3 save pending", async () => {
    const e = origin(), a = e.page("draft", true);
    e.hold();
    a.save(); a.submit(); await drain();
    check(!e.requests.length, "no one-off while first save waits");
    e.release(); await drain();
    check(a.idle() && e.writes === 1, "save releases controls");
  });
  await run("T4 draft", async () => {
    const e = origin(), a = e.page("draft", true);
    a.submit(); await drain(); e.requests[0].reply(); await drain();
    check(!e.writes && a.rows().length === 1 && a.idle(), "one-off remains in memory");
  });
  await run("T4 new save and search", async () => {
    const e = origin(), a = e.page("draft", true);
    a.submit(true, false); await drain();
    e.requests[0].reply(); await drain();
    check(e.writes === 2 && e.requests.length === 1 && a.idle() &&
      a.rows()[0].state === "complete", "new draft saved and searched normally");
  });
  await run("T4 legacy", async () => {
    const e = origin(false), a = e.page("ordinary");
    a.edit(); await a.save();
    a.submit(false, false); await drain(); e.requests[0].reply(); await drain();
    check(e.requests.length === 1 && e.requests[0].path === "/api/pubmed/search" &&
      e.rows().length === 2 && e.rows()[1].state === "complete" && a.idle(), "ordinary without locks");
    check(e.topic().saved.query === "beta" && e.writes === 2, "save and writeback");
  });
  log("original", assertions, "failures", failures);
  for (const sync of [true, false]) await run("C1 stale after cross reset sync=" + sync, async () => {
    const e = origin(true, true), a = e.page("A"), b = e.page("B");
    e.hold();
    b.reset(); a.submit(false, sync);
    e.snapshot("held");
    e.release(); await drain();
    e.snapshot("after handoff before notification");
    check(!e.requests.length && !e.writes && !e.topic(), "no stale dispatch or revival");
    e.deliver("A"); await drain(); e.deliver("B");
    e.snapshot("after notification");
    check(!e.requests.length && !e.topic() && a.empty() && b.empty() && a.idle() && b.idle(),
      "both pages clear and idle");
    a.create(); await a.save(); e.deliver("B");
    b.create(); await b.save(); e.deliver("A");
    e.snapshot("reuse");
    check(e.writes === 2 && e.topic()?.saved.query === "beta", "both pages save after reset");
  });
  await run("C1 response after clear", async () => {
    const e = origin(true, true), a = e.page("A"), b = e.page("B");
    a.submit(); await drain();
    e.deliver("B"); await b.reset();
    e.requests[0].reply(); await drain();
    e.snapshot("late reply before event");
    e.deliver("A"); await drain();
    check(e.requests.length === 1 && e.writes === 1 && !e.topic() && a.idle() && a.empty(),
      "late success cannot restore cleared data");
  });
  for (const save of [false, true]) await run("C3 delayed save=" + save, async () => {
    const e = origin(true, true), a = e.page("A"), b = e.page("B");
    a.edit(); e.hold(); a.submit(save); b.submit(); e.release(); await drain();
    e.snapshot("B stale on entry");
    check(e.requests.length === 1 && e.requests[0].name === "A" && e.writes === 1,
      "stale second page cannot publish over first reservation");
    e.deliver("B"); await drain();
    e.snapshot("reservations");
    const r = e.requests;
    const paired = rows => rows.length === 3 && JSON.stringify(rows[0]) === JSON.stringify(old) &&
      r.length === 2 && new Set(r.map(x => x.id)).size === 2 &&
      new Set(r.map(x => x.batch)).size === 2 && r.every((x, i) =>
        x.name === ["A", "B"][i] && rows[i+1].batch_id === x.batch &&
        rows[i+1].request_id === x.id && rows[i+1].query === ["beta", "alpha"][i]);
    check(paired(e.rows()) && e.rows().slice(1).every(x => x.awaitingResponse) &&
      e.topic().saved.query === (save ? "beta" : "alpha"), "both reservations and history retained");
    r[1].reply(); await drain(); r[0].reply(); await drain();
    e.snapshot("A stale on reverse writeback");
    check(e.rows().length === 3 && e.rows()[1].awaitingResponse && e.rows()[2].reason === r[1].id,
      "delayed first page cannot overwrite completed second batch");
    e.deliver("A"); await drain(); e.deliver("B");
    e.snapshot("reverse complete");
    const rows = e.page("reload").rows();
    check(paired(rows) && rows.slice(1).every(x => x.state === "complete" && x.reason === x.request_id)
      && !e.unlocked && a.idle() && b.idle(), "reload after reverse writes preserves pairs");
  });
  for (const fault of ["openFail", "abort"]) await run("C3 " + fault, async () => {
    const e = origin(true, true), a = e.page("A");
    e[fault] = true;
    a.submit(); await drain(); e.snapshot(fault);
    check(!e.requests.length && !e.writes && a.idle() && a.message().includes("未发送"),
      "marker failure rejects dispatch and releases busy");
  });
  await run("C3 stale timeout", async () => {
    const e = origin(true, true), a = e.page("A"), b = e.page("B");
    b.edit(); await b.save(); a.submit(); await drain();
    e.snapshot("notification withheld");
    e.expire(); await drain();
    check(!e.requests.length && a.idle() && a.message().includes("未发送") &&
      e.topic().saved.query === "beta", "timeout cannot authorize a stale write");
    e.deliver("A"); a.submit(); await drain();
    check(e.requests.length === 1 && e.requests[0].batch && e.topic().saved.query === "beta",
      "fresh confirmation after timeout");
  });
  await run("C3 rollback", async () => {
    const e = origin(true, true), a = e.page("A"), b = e.page("B");
    e.fail = true; a.submit(); await drain();
    e.fail = false; b.submit(); await drain();
    check(a.idle() && e.requests.length === 1 && e.requests[0].name === "B" &&
      e.rows().length === 2, "quota rollback allows next holder");
  });
  await run("C3 delayed status recovery", async () => {
    const e = origin(true, true), a = e.page("A"), b = e.page("B");
    a.edit(); a.submit(true); b.submit(); await drain();
    e.deliver("B"); await drain();
    const reload = e.page("reload");
    for (const row of reload.rows().slice(1).reverse()) await reload.recover(row);
    e.snapshot("recovered by reload");
    for (const request of e.requests.slice().reverse()) {
      request.reply(false); await drain();
      e.deliver(request.name); await drain();
    }
    e.snapshot("after late failures");
    check(e.requests.length === 2 && e.statuses.length === 2 && e.rows().length === 3 &&
      e.requests.every((x, i) => e.statuses[1-i].request_id === x.id &&
        e.statuses[1-i].recover && e.rows().some(y => y.request_id === x.id &&
          y.batch_id === x.batch && y.reason === x.id && y.state === "complete")) &&
      a.idle() && b.idle(), "reload reverse status and stale lost replies retain both");
  });
  await run("C1 stale empty reset", async () => {
    const e = origin(true, true), a = e.page("A"), b = e.page("B");
    await a.reset(); e.deliver("B");
    a.create(); await a.save();
    e.snapshot("B still sees empty");
    await b.reset(); e.deliver("A");
    e.snapshot("clear newer save");
    check(!e.unlocked && !e.topic() && a.empty() && b.empty() && !e.requests.length,
      "empty local cache cannot skip clearing newer save");
  });
  log("previous", assertions, "failures", failures);
  await run("R2 interrupted reset and stale empty retry", async () => {
    const e = origin(true, true), a = e.page("A"), b = e.page("B");
    await a.reset(); e.deliver("B");
    a.create(); await a.save();
    const prior = e.topic().id;
    const c = e.page("C");
    e.snapshot("A saved while B sees empty");
    e.exitOnCommit = "A";
    a.reset(); await drain();
    e.snapshot("interrupted");
    check(e.topic()?.id === prior && !e.exitOnCommit && b.empty(), "history remains at crash point");
    c.submit(); await drain(); e.expire(); await drain();
    check(c.idle() && !e.requests.length, "another reader cannot send during interrupted clear");
    await b.reset(); e.deliver("C"); await drain();
    e.snapshot("B reset returned");
    const fresh = e.page("fresh");
    check(e.absent() && fresh.empty() && c.empty() && b.cleared() && b.empty() && b.idle(),
      "successful retry really deleted history for a fresh page");
    b.create(); await b.save(); e.deliver("fresh");
    e.snapshot("B saved again");
    check(e.topic()?.id && e.topic().id !== prior && e.topic().saved.query === "beta" &&
      !fresh.empty() && !e.requests.length && !e.unlocked, "can save again without stale sends");
  });
  for (const clear of ["none", "before", "queued", "local", "resume", "duplicate"]) {
    await run("R2 ordinary reply timeout clear=" + clear, async () => {
      const e = origin(true, true), a = e.page("A"), b = e.page("B");
      a.submit(false, false); await drain();
      b.edit(); await b.save();
      const paper = {pmid:"123", title:"synthetic", authors:"", journal:"", year:"", doi:""};
      const valid = row => row?.state === "complete" && row.query === "alpha" &&
        !row.request_id && row.items[0]?.pmid === "123";
      e.requests[0].reply(true, {...result("ordinary"), hit_count:1, fetched_count:1, items:[paper]});
      await drain(); e.snapshot("response blocked on stale view");
      e.expire(); await drain();
      const retained = a.rows().find(valid);
      log("local after timeout", JSON.stringify(a.rows()), a.warning());
      check(a.idle() && retained && a.warning().includes("暂存") && e.rows().length === 1 && e.topic().saved.query === "beta",
        "successful ordinary result retained locally without overwriting B");
      if (clear === "resume") { e.resume("A"); await drain(); }
      if (clear === "duplicate") await b.save();
      if (clear === "before") await b.reset();
      if (clear === "local") await a.reset();
      if (clear === "queued") { e.hold(); b.reset(); }
      e.deliver("A"); await drain();
      if (clear === "queued") {
        e.release(); await drain(); e.deliver("A"); await drain();
      }
      e.deliver("B"); await drain();
      e.snapshot("notification processed");
      const fresh = e.page("fresh");
      if (["none", "resume", "duplicate"].includes(clear)) {
        const rows = fresh.rows();
        check(e.writes === (clear === "duplicate" ? 3 : 2) && rows.length === 2 &&
          JSON.stringify(rows[0]) === JSON.stringify(old) &&
          valid(rows[1]) && rows[1].batch_id === retained?.batch_id && e.topic().saved.query === "beta",
          "fresh history has original result exactly once alongside B save");
      } else {
        check(e.absent() && a.empty() && b.empty() && fresh.empty() && e.writes === 1,
          "reset discards buffered reply without resurrection");
      }
      check(a.idle() && e.requests.length === 1 && e.requests[0].path === "/api/pubmed/search" &&
        !e.statuses.length && !e.unlocked, "no resubmission or status request");
    });
  }
  log("assertions", assertions, "failures", failures);
  finished = true;
})();
