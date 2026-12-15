"use strict";

const storageKey = "research-radar-guest-v1";
const find = selector => document.querySelector(selector);
const clone = id => document.getElementById(id).content.cloneNode(true);
const register = find("#register form");
const error = find("#register [role=alert]");
const statusLine = find("[role=status]");
const detail = find("#detail");
let persistent = true;

function initial() {
  return {queries: [0, 0], versions: [1, 2], tracking: true, journals: []};
}

function store(next, renewReceipts = true) {
  if (renewReceipts) next.generation = crypto.getRandomValues(new Uint32Array(4)).join("-");
  try {
    localStorage.setItem(storageKey, JSON.stringify(next));
  } catch {
    persistent = false;
    find("#storage").textContent = "浏览器未能保存，修改仅在本页有效。";
  }
  return next;
}

function load() {
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey));
    if (saved?.generation && saved.queries?.length === 2 && saved.versions?.length === 2
        && Array.isArray(saved.journals)) return saved;
  } catch {
    // Start a fresh demonstration if storage is unavailable or damaged.
  }
  return store(initial());
}

let state = load();
// Pending choices stay in this page only. Versions and receipts use saved state.
let choices = [...state.queries];

function save(message) {
  store(state);
  history.replaceState(null, "", location.pathname);
  render();
  statusLine.textContent = message;
}

function toggle(article, enabled, name, action) {
  const button = document.createElement("button");
  button.textContent = name ? (enabled ? "暂停" : "恢复") : (enabled ? "暂停跟踪" : "开启跟踪");
  if (name) button.setAttribute("aria-label", button.textContent + " " + name);
  button.onclick = action;
  article.querySelector(".panel-heading").append(button);
}

function render() {
  statusLine.textContent = "";
  const changed = state.versions.map((version, i) => Number(version !== i + 1));
  const mask = changed[0] + 2 * changed[1];
  find("#total").replaceChildren(clone(`total-${mask}-${Number(!!state.journals.length)}`));
  const topics = find("#topics");
  topics.replaceChildren();
  state.queries.forEach((index, i) => {
    const card = clone(`topic${i + 1}-${changed[i]}-1`);
    const article = card.querySelector("article");
    article.querySelector(".muted").append(" · v" + state.versions[i]);
    article.append(clone("query"));
    const select = article.querySelector("select");
    const form = article.querySelector("form");
    const impact = form.querySelector(".muted");
    impact.id = "impact-" + i;
    impact.textContent = i === 0
      ? "更改后创建新版本，清空课题 A 和关联关键论文 A 的检查记录，课题 B 不受影响。"
      : "更改后创建新版本，仅清空课题 B 的检查记录。";
    form.querySelector("button").setAttribute("aria-describedby", impact.id);
    select.selectedIndex = choices[i];
    function updateChoice() {
      choices[i] = select.selectedIndex;
      form.querySelector("strong").textContent = choices[i] === index ? "" : "未保存";
    }
    select.onchange = updateChoice;
    updateChoice();
    form.onsubmit = event => {
      event.preventDefault();
      if (select.selectedIndex === index) {
        statusLine.textContent = "检索式未改变。";
        return;
      }
      state.queries[i] = select.selectedIndex;
      state.versions[i] = Math.max(...state.versions) + 1;
      save("检索式已保存，新版本尚未检查。");
    };
    topics.append(card);
  });

  const seed = clone(`seed1-${changed[0]}-${Number(state.tracking)}`);
  seed.querySelector(".muted").append(" · v" + state.versions[0]);
  toggle(seed, state.tracking, "", () => {
    state.tracking = !state.tracking;
    save(state.tracking ? "已开启跟踪。" : "已暂停跟踪。");
  });
  find("#tracking").replaceChildren(seed);

  find("#count").textContent = state.journals.length;
  const journals = find("#journals");
  journals.replaceChildren();
  for (const journal of state.journals) {
    const card = clone("journal-" + Number(journal.enabled));
    card.querySelector("article").setAttribute("aria-label", journal.name);
    card.querySelector("h3").textContent = journal.name;
    card.querySelector(".muted").append(` · ISSN ${journal.issn} · 起始 ${journal.start}`);
    toggle(card, journal.enabled, journal.name, () => {
      journal.enabled = !journal.enabled;
      save(journal.enabled ? "已恢复期刊订阅。" : "已暂停期刊订阅。");
    });
    journals.append(card);
  }
  // A receipt link is valid only in the snapshot from which it was opened.
  for (const link of document.querySelectorAll("article a, #total a")) {
    link.hash += "/" + state.generation;
    const item = link.closest("li");
    if (item) link.hash += "/" + workId(item);
  }
  showReceipt();
}

// The shared results renderer prints the canonical work number as #N.
function workId(item) {
  return item.querySelector("span.muted").textContent.slice(1);
}

function showReceipt() {
  detail.replaceChildren();
  detail.hidden = !location.hash;
  if (detail.hidden) return;
  const current = Array.from(document.querySelectorAll("article a, #total a"))
    .some(link => link.hash === location.hash);
  if (current) {
    const [receipt, , work] = location.hash.slice(1).split("/");
    detail.append(clone(receipt));
    if (work) {
      const item = Array.from(detail.querySelectorAll("li")).find(row => workId(row) === work);
      if (item) {
        const marker = document.createElement("strong");
        marker.textContent = "本次查看 · ";
        item.prepend(marker);
      }
    }
    const results = detail.querySelector("details");
    if (results) results.open = true;
  } else {
    detail.textContent = "此明细已失效，请从当前结果重新查看。";
  }
  const back = document.createElement("a");
  back.href = "#";
  back.textContent = "返回订阅中心";
  detail.append(back);
  detail.focus();
}

register.onsubmit = event => {
  event.preventDefault();
  const data = new FormData(register);
  const name = data.get("name").trim();
  const raw = data.get("issn").trim().toUpperCase();
  const start = data.get("start");
  if (!name || !/^\d{4}-\d\d-\d\d$/.test(start)) {
    error.textContent = "请填写期刊名称和有效起始日期。";
    return;
  }
  if (!/^\d{4}-?\d{3}[\dX]$/.test(raw)) {
    error.textContent = "请填写有效的 ISSN。";
    return;
  }
  const digits = raw.replace("-", "");
  const sum = [...digits].reduce((s, c, i) => s + (c === "X" ? 10 : Number(c)) * (8 - i), 0);
  if (sum % 11) {
    error.textContent = "ISSN 校验位错误。";
    return;
  }
  const issn = digits.slice(0, 4) + "-" + digits.slice(4);
  if (state.journals.some(journal => journal.issn === issn)) {
    error.textContent = "此 ISSN 已登记。";
    return;
  }
  state.journals.unshift({name, issn, start, enabled: true});
  error.textContent = "";
  register.reset();
  save("期刊已登记，尚未检查。");
};

find("#reset").onclick = () => {
  state = initial();
  resetSearch();
  choices = [...state.queries];
  error.textContent = "";
  register.reset();
  find("#register").open = false;
  save("已恢复初始合成样例。");
  window.scrollTo(0, 0);
};

function refresh() {
  if (persistent) {
    const next = load();
    choices = choices.map((choice, i) =>
      next.versions[i] === state.versions[i] ? choice : next.queries[i]);
    state = next;
    resetSearch();
  }
  render();
}

window.addEventListener("hashchange", showReceipt);
window.addEventListener("storage", event => {
  if (!event.key || event.key === storageKey) refresh();
});
window.addEventListener("pageshow", event => { if (event.persisted) refresh(); });
render();

// One-off searches share the guest reset boundary, never subscription totals.
const source = "合成 PubMed";
const catalog = [
  {title: "FMT 练习甲", pmid: "900111001", crdt: "2025-01-01", year: 2024,
   authors: "练习作者甲", journal: "虚构期刊", doi: "10.1234/test"},
  {title: "FMT 随访练习乙", pmid: "900111002", crdt: "2025-01-02", year: 2025,
   authors: "练习作者乙", journal: "虚构期刊"},
  {title: "菌群移植随访练习丙", pmid: "900111003", crdt: "2025-01-03", year: 2025, journal: "虚构期刊"}
];

function collect(batches) {
  const papers = [];
  const identifiers = new Map();
  for (const batch of batches) {
    if (batch.state !== "complete") continue;
    for (const item of batch.items) {
      const keys = [item.pmid && "pmid:" + item.pmid,
                    item.doi && "doi:" + item.doi.trim().toLowerCase().replace(/^(?:doi:\s*|(?:https?:\/\/)?(?:dx\.)?doi\.org\/)/, "")].filter(Boolean);
      const matches = new Set(keys.map(key => identifiers.get(key)).filter(Boolean));
      let [paper] = matches;
      if (!keys.length || matches.size > 1 || (paper && keys.some(key =>
        paper.keys.some(old => old.split(":")[0] === key.split(":")[0] && old !== key)))) {
        throw new Error("书目标识缺失或冲突，待核");
      }
      if (!paper) {
        paper = {...item, keys: [], source: batch.source, batch_ids: []};
        papers.push(paper);
      }
      for (const key of keys) {
        if (!identifiers.has(key)) paper.keys.push(key);
        identifiers.set(key, paper);
      }
      paper.pmid ||= item.pmid;
      paper.doi ||= item.doi;
      if (!paper.batch_ids.includes(batch.batch_id)) paper.batch_ids.push(batch.batch_id);
    }
  }
  return papers;
}

function downloadCsv(filename, columns, rows) {
  function cell(value) {
    const raw = String(value ?? "");
    const safe = /^[\s\p{C}]*[=+@\-＝＋＠－]|^[\t\r\n]/u.test(raw) ? "'" + raw : raw;
    return '"' + safe.replaceAll('"', '""') + '"';
  }
  const lines = rows.map(row => columns.map(key => cell(row[key])).join(","));
  const link = document.createElement("a");
  const csv = "\uFEFF" + [columns.join(","), ...lines].join("\r\n");
  link.href = "data:text/csv;charset=utf-8," + encodeURIComponent(csv);
  link.download = "合成-" + filename + ".csv";
  link.click();
}

const search = find("#guest-search");
const editor = find("#editor");
const searchForm = search.querySelector("form");
const fields = ["name", "query", "start", "end"];
const drafts = new Map();
let current;

function element(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

function action(label, handler) {
  const button = element("button", label);
  button.onclick = handler;
  return button;
}

function listTopics() {
  const list = find("#saved-topics");
  list.replaceChildren();
  for (const topic of drafts.values()) {
    const label = topic.saved?.name || topic.input.name || "未命名";
    const button = action(label + " · " + topic.id.slice(-5) + (topic.saved ? "" : " 草稿"), () => openTopic(topic));
    button.setAttribute("aria-pressed", String(topic === current));
    list.append(button);
  }
}

function resetSearch() {
  current = null;
  drafts.clear();
  for (const saved of state.searches || []) {
    drafts.set(saved.id, {...saved, input: saved.saved});
  }
  editor.hidden = true;
  searchForm.reset();
  for (const id of ["#round", "#collection", "#search-state"]) find(id).replaceChildren();
  listTopics();
}

function openTopic(topic) {
  current = topic;
  editor.hidden = false;
  for (const key of fields) find("#topic-" + key).value = topic.input[key];
  listTopics();
  displaySearch();
  find("#topic-name").focus();
}

function readInput() {
  return Object.fromEntries(fields.map(key => [key, find("#topic-" + key).value.trim()]));
}

find("#create-topic").onclick = () => {
  searchForm.reset();
  const topic = {id: "T" + crypto.getRandomValues(new Uint32Array(2)).join("-"),
                 input: readInput(), version: 0, batches: []};
  drafts.set(topic.id, topic);
  openTopic(topic);
};

function same(a, b) {
  return fields.every(key => a[key] === b?.[key]);
}

function validation({name, query, start, end}) {
  if (!name || !query || !start || !end) return "未完成，请填写课题、检索词和起止日期";
  if (start.length !== 10 || end.length !== 10 || start > end) return "失败，请检查建档日期和先后顺序";
  return "";
}

function persistSearch() {
  state.searches = [...drafts.values()].filter(t => t.saved).map(({input, ...rest}) => rest);
  store(state, false);
  listTopics();
}

function versionForInput() {
  if (!same(current.input, current.last)) {
    current.version++;
    current.last = current.input;
  }
  return current.version;
}

find("#save-topic").onclick = () => {
  current.input = readInput();
  const problem = validation(current.input);
  if (problem) {
    displaySearch("保存" + problem);
    return;
  }
  current.saved = current.input;
  current.savedVersion = versionForInput();
  persistSearch();
  displaySearch();
};

searchForm.oninput = () => {
  current.input = readInput();
  displaySearch("", false);
};

searchForm.onsubmit = event => {
  event.preventDefault();
  current.input = readInput();
  const problem = validation(current.input);
  const batch = {...current.input, topic_id: current.id, version: versionForInput(),
    batch_id: current.id + "-" + (current.batches.length + 1), source, date_basis: "crdt",
    executed_at: new Date().toISOString(), state: "failed", problem};
  if (problem) {
    if (problem.startsWith("未完成")) batch.state = "incomplete";
  } else {
    const terms = batch.query.toLowerCase().split(/\s+/);
    const items = catalog.filter(item => batch.start <= item.crdt && item.crdt <= batch.end &&
      terms.every(term => item.title.toLowerCase().includes(term))).map(item => ({...item}));
    const result = {...batch, items, state: "complete"};
    try {
      collect([...current.batches, result]);
      Object.assign(batch, result, {hit_count: items.length, unique_count: collect([result]).length});
    } catch (error) {
      batch.problem = "失败，" + error.message;
    }
  }
  current.batches.push(batch);
  if (current.saved) persistSearch();
  else listTopics();
  displaySearch();
  find("#search-state").focus();
};

function paperList(papers) {
  const list = element("ol", "");
  for (const paper of papers) {
    const row = element("li", "");
    row.append(element("strong", paper.title), element("p",
      [paper.authors, paper.journal, paper.year, paper.pmid && "PMID " + paper.pmid,
       paper.doi, paper.source, "建档 " + paper.crdt].filter(Boolean).join(" · ")),
      element("small", "批次 " + paper.batch_ids.join("、")));
    list.append(row);
  }
  return list;
}

function outcome(batch) {
  return batch.problem || (batch.hit_count
    ? `命中 ${batch.hit_count} 条 · 去重 ${batch.unique_count} 篇` : "无结果 · 命中 0 条");
}

function exportButtons(papers, batches) {
  const controls = element("div", "");
  controls.setAttribute("role", "group");
  controls.setAttribute("aria-label", batches.length === 1 ? "下载批次 " + batches[0].batch_id : "下载全部批次");
  controls.className = "exports";
  if (papers.length) controls.append(action("下载待筛题录 CSV", () => downloadCsv("待筛题录",
    ["title", "authors", "year", "journal", "pmid", "doi", "source", "batch_ids"],
    papers.map(p => ({...p, batch_ids: p.batch_ids.join("|")})))));
  controls.append(action("下载检索记录 CSV", () => downloadCsv("检索记录",
    ["topic_id", "version", "batch_id", "source", "query", "date_basis", "start", "end",
     "executed_at", "state", "hit_count", "unique_count"], batches)));
  return controls;
}

function displaySearch(message = "", rebuild = true) {
  const {input, batches, saved} = current;
  const active = batches.findLast(batch => same(input, batch));
  const line = find("#search-state");
  line.tabIndex = -1;
  const savedText = same(input, saved) ? "已保存 v" + current.savedVersion : "条件未保存";
  line.textContent = [persistent ? savedText : "保存失败，仅本页有效", message,
    active ? (active.problem || "已执行 v" + active.version + " · " + outcome(active)) : "当前条件未执行"].filter(Boolean).join(" · ");
  const round = find("#round");
  round.replaceChildren();
  if (active?.state === "complete" && active.hit_count) {
    round.append(element("h3", "当前条件最近一轮 · 待筛题录"), paperList(collect([active])));
  }
  if (!rebuild) return;
  const collection = find("#collection");
  collection.replaceChildren();
  if (!batches.length) return;
  const complete = batches.filter(b => b.state === "complete");
  const papers = collect(complete);
  const hits = complete.reduce((sum, batch) => sum + batch.hit_count, 0);
  collection.append(element("h3", "本课题 · 全部批次"),
    element("p", complete.length
      ? `${complete.length} 轮成功 · ${hits} 条命中 · ${papers.length} 篇唯一论文`
      : "暂无成功批次"),
    element("p", "仅汇总成功批次。待筛论文数不代表研究数或最终纳入数。"));
  const downloads = exportButtons(papers, batches);
  collection.append(downloads, paperList(papers), element("h3", "检索记录 · UTC"));
  for (const batch of [...batches].reverse()) {
    const record = element("details", "");
    record.append(element("summary", `v${batch.version} · ${batch.query} · ${outcome(batch)}`),
      element("p", `${batch.name} · ${batch.source} · 建档日 crdt ${batch.start} 至 ${batch.end}`),
      element("p", batch.executed_at + " · 批次 " + batch.batch_id));
    const items = collect([batch]);
    if (items.length) record.append(paperList(items));
    record.append(element("p", "仅导出此批次"), exportButtons(items, [batch]));
    collection.append(record);
  }
}
resetSearch();
