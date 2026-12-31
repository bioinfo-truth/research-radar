// Shared by the demo and live bundles. In PubMed, distinct PMIDs may share a DOI.
function usable(batch) {
  return ["complete", "truncated", "partial"].includes(batch.state);
}

function collect(batches) {
  const papers = [];
  const identifiers = new Map();
  for (const batch of batches) {
    if (!usable(batch)) continue;
    for (const item of batch.items) {
      const keys = [item.pmid && "pmid:" + item.pmid,
                    !live && item.doi && "doi:" + item.doi.trim().toLowerCase().replace(/^(?:doi:\s*|(?:https?:\/\/)?(?:dx\.)?doi\.org\/)/, "")].filter(Boolean);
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
  link.href = live ? csvObject(csv) : "data:text/csv;charset=utf-8," + encodeURIComponent(csv);
  link.download = (live ? "PubMed-" : "合成-") + filename + ".csv";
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
  if (live) clearDraft();
  find("#round").replaceChildren();
  find("#collection").replaceChildren(...(live ? [find("#round")] : []));
  find("#search-state").replaceChildren();
  listTopics();
}

function openTopic(topic) {
  current = topic;
  editor.hidden = false;
  for (const key of fields) find("#topic-" + key).value = topic.input[key];
  listTopics();
  if (live) showDraft();
  if (live && zotero) loadConnection(topic);
  else displaySearch();
  find("#topic-name").focus();
}

function readInput() {
  const input = Object.fromEntries(fields.map(key => [key, find("#topic-" + key).value.trim()]));
  return live ? liveInput(input) : input;
}

find("#create-topic").onclick = () => {
  searchForm.reset();
  current = null;
  if (live) recentDates();
  const topic = {id: "T" + crypto.getRandomValues(new Uint32Array(2)).join("-"),
                 input: readInput(), version: 0, batches: []};
  drafts.set(topic.id, topic);
  openTopic(topic);
};

function same(a, b) {
  if (live && (a?.basis ?? a?.name) !== (b?.basis ?? b?.name)) return false;
  return fields.every(key => a[key] === b?.[key]);
}

function validation({name, query, start, end}) {
  if (live) {
    if ([...query].length > 300) return "检索式超过 300 字，请缩短后再保存或检索";
    if (!query) return "未完成，请填写 1–300 字检索式";
    if (/[\x00-\x1f\x7f]/.test(query)) return "检索式含控制字符，请删除后重试";
    if (searchForm.querySelector("input:invalid")) return "失败，请检查建档日期";
    if (!start && !end) return "";
    if (!start || !end) return "未完成，请同时填写起止日期或全部留空";
  }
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

find("#save-topic").onclick = async () => {
  current.input = readInput();
  const problem = validation(current.input);
  if (problem) {
    displaySearch("保存" + problem);
    return;
  }
  if (live) {
    const topic = current;
    if (saving.has(topic)) return;
    const input = topic.input;
    const changes = {saved: input, savedVersion: versionForInput(), last: input};
    // A draft awaiting its first save must not dispatch as a one-off.
    saving.add(topic);
    displaySearch("", false);
    const ok = await commitTopic(latest => storeTopic(latest, topic, changes));
    saving.delete(topic);
    if (current === topic) displaySearch(ok ? "" : "保存失败，请检查本机记录");
    return;
  }
  current.saved = current.input;
  current.savedVersion = versionForInput();
  persistSearch();
  displaySearch();
};

searchForm.oninput = event => {
  if (!fields.some(key => event.target.id === "topic-" + key)) return;
  if (live) editDraft(event.target);
  current.input = readInput();
  if (live && !current.saved) listTopics();
  displaySearch("", false);
};

searchForm.onsubmit = event => event.preventDefault();
if (live) {
  searchForm.querySelector(".primary").onclick = executeSearch;
  find("#save-search").onclick = event => executeSearch(event, true);
} else searchForm.onsubmit = executeSearch;

async function executeSearch(event, save = false) {
  event.preventDefault();
  const topic = current;
  // A fast response can finish between clicks of the same double-click.
  if (live && (event.detail > 1 || pending.has(topic) || saving.has(topic))) return;
  const preview = current.input;
  current.input = readInput();
  const problem = validation(current.input);
  if (live && !problem && !same(preview, current.input)) {
    displaySearch("条件有变，请核对预览后重新确认", false);
    return;
  }
  if (live && problem) {
    displaySearch(problem, false);
    find("#search-state").focus();
    return;
  }
  if (live && !confirmDraft()) return;
  const suffix = live ? crypto.getRandomValues(new Uint32Array(3)).join("-") : current.batches.length + 1;
  const batch = {...current.input, topic_id: current.id, version: versionForInput(),
    batch_id: current.id + "-" + suffix, source, date_basis: "crdt",
    executed_at: new Date().toISOString(), state: "failed", problem};
  if (problem) {
    if (problem.startsWith("未完成")) batch.state = "incomplete";
  } else if (live) {
    return searchLive(topic, batch, save);
  } else {
    searchDemo(batch);
  }
  topic.batches.push(batch);
  if (topic.saved) persistSearch();
  else listTopics();
  if (topic !== current) return;
  displaySearch();
  if (!live) find("#search-state").focus();
}

function paperList(papers) {
  const list = element("ol", "");
  for (const paper of papers) {
    const row = element("li", "");
    if (live) appendCitation(row, paper);
    else row.append(element("strong", paper.title), element("p",
      [paper.authors, paper.journal, paper.year, paper.pmid && "PMID " + paper.pmid,
       paper.doi, paper.source, "建档 " + paper.crdt].filter(Boolean).join(" · ")),
      element("small", "批次 " + paper.batch_ids.join("、")));
    list.append(row);
  }
  return list;
}

function outcome(batch) {
  if (live) return batch.problem || liveOutcome(batch);
  return batch.problem || (batch.hit_count
    ? `命中 ${batch.hit_count} 条 · 去重 ${batch.unique_count} 篇` : "无结果 · 命中 0 条");
}

function exportButtons(papers, batches) {
  const controls = element("div", "");
  controls.setAttribute("role", "group");
  controls.setAttribute("aria-label", batches.length === 1 ? "下载批次 " + batches[0].batch_id : "下载全部批次");
  controls.className = "exports";
  if (papers.length) controls.append(action("下载待筛题录 CSV", () => downloadCsv("待筛题录",
    ["title", "authors", "year", "journal", "pmid", "doi", "source", "batch_ids",
     ...(live ? ["date_basis", "start", "end"] : [])],
    papers.map(p => ({...p, batch_ids: p.batch_ids.join("|"), ...(live ? citationDates(p, batches) : {})})))));
  controls.append(action("下载检索记录 CSV", () => downloadCsv("检索记录",
    ["topic_id", "version", "batch_id", "source", "query", "date_basis", "start", "end",
     "executed_at", "state", "hit_count", "unique_count",
     ...(live ? ["fetched_count", "limit", "reason"] : [])], batches)));
  return controls;
}

function displaySearch(message = "", rebuild = true) {
  const {input, batches, saved} = current;
  const active = batches.findLast(batch => same(input, batch));
  const line = find("#search-state");
  line.tabIndex = -1;
  const savedText = same(input, saved) ? "已保存 v" + current.savedVersion : "条件未保存";
  const busy = live && pending.has(current);
  const submit = searchForm.querySelector(".primary");
  submit.disabled = busy || (live && saving.has(current));
  if (live) {
    const combined = find("#save-search");
    combined.hidden = same(input, saved);
    combined.disabled = submit.disabled;
    submit.textContent = busy ? "检索中…" : saved ? "确认检索 PubMed" : "只查一次 · 确认检索 PubMed";
    previewDraft();
    renderReceipt(find("#z-receipt"), active);
  }
  line.dataset.state = message ? "failed" : active?.state || "";
  line.textContent = [busy ? "正在检索 PubMed" : "", persistent ? savedText : "保存失败，仅本页有效", message,
    active ? (active.problem || "已执行 v" + active.version + " · " + outcome(active)) : "当前条件未执行"].filter(Boolean).join(" · ");
  const round = find("#round");
  round.replaceChildren();
  if (active && usable(active) && active.items.length) {
    round.append(element("h3", "当前条件最近一轮 · 待筛题录"), paperList(collect([active])));
  }
  if (!rebuild) return;
  const collection = find("#collection");
  collection.replaceChildren(...(live ? [round] : []));
  if (!batches.length) return;
  const included = batches.filter(usable);
  const papers = collect(included);
  const hits = included.reduce((sum, batch) => sum + batch.hit_count, 0);
  collection.append(element("h3", "本课题 · 全部批次"));
  if (live) {
    const unresolved = batches.filter(needsRecovery).length;
    const fetched = included.reduce((sum, batch) => sum + batch.fetched_count, 0);
    const totals = unresolved
      ? `已确认实取 ${fetched} 条 · 另有 ${unresolved} 轮待核`
      : `实取 ${fetched} 条`;
    const unknown = !included.length || included.some(batch => batch.hit_count === null);
    const unfinished = batches.filter(batch => batch.state !== "complete").length;
    collection.append(element("p", `${batches.length} 轮 · 未完成 ${unfinished} 轮 · 累计命中 ${unknown ? "未知" : hits} · ${totals} · 唯一待筛 ${papers.length} 篇`),
      element("p", "仅汇总有响应的成功、截断和部分完成批次。按 PMID 去重，待筛数不代表最终纳入数。"));
  } else {
    collection.append(element("p", included.length
      ? `${included.length} 轮成功 · ${hits} 条命中 · ${papers.length} 篇唯一论文`
      : "暂无成功批次"),
      element("p", "仅汇总成功批次。待筛论文数不代表研究数或最终纳入数。"));
  }
  const downloads = exportButtons(papers, batches);
  if (live) {
    downloads.setAttribute("aria-label", "下载本课题全部批次");
    collection.append(downloads, round, element("h3", "全部批次 · 去重题录"));
  } else collection.append(downloads);
  collection.append(paperList(papers), element("h3", "检索记录 · UTC"));
  for (const batch of [...batches].reverse()) {
    const record = element("details", "");
    const range = batch.start || batch.end ? batch.start + " 至 " + batch.end : "不限日期";
    record.append(element("summary", `v${batch.version} · ${batch.query} · ${outcome(batch)}`),
      element("p", `${batch.name} · ${batch.source} · 建档日 crdt ${range}`),
      element("p", batch.executed_at + " · 批次 " + batch.batch_id));
    if (live) renderReceipt(record, batch);
    const items = collect([batch]);
    if (items.length) record.append(paperList(items));
    record.append(element("p", "仅导出此批次"), exportButtons(items, [batch]));
    collection.append(record);
  }
}
resetSearch();
