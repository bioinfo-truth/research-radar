"use strict";

// This adapter is bundled only for the same-origin page.
const live = true;
const source = "PubMed";
const storageKey = "research-radar-guest-pubmed-v1";
const find = selector => document.querySelector(selector);
const pending = new Map();
const saving = new WeakSet();
let persistent = true;

function store(next) {
  try {
    const serialized = JSON.stringify(next);
    localStorage.setItem(storageKey, serialized);
    if (localStorage.getItem(storageKey) !== serialized) throw new Error("save failed");
    persistent = true;
    find("#storage").textContent = "";
  } catch {
    persistent = false;
    find("#storage").textContent = "保存失败，最新记录仅在本页有效，请先导出。";
  }
}

function readHistory(raw = localStorage.getItem(storageKey)) {
  if (raw === null) return {searches: []};
  const saved = JSON.parse(raw);
  if (!Array.isArray(saved?.searches)) throw new Error("invalid history");
  return saved;
}

function load() {
  try {
    return readHistory();
  } catch {
    persistent = false;
    find("#storage").textContent = "无法读取本机记录。";
  }
  return {searches: []};
}

let state = load();

// Web Locks serialize writers, but another renderer's localStorage cache
// can lag behind lock handoff. Keep ONLY a commit token in IndexedDB.
// undefined = legacy history, null = confirmed removal. An interrupted
// reset must never authorize reads, even from an already empty renderer.
const clearing = "clearing";
function openHistoryClock() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(storageKey, 1);
    let expired = false;
    function fail() {
      expired = true;
      clearTimeout(timer);
      reject(new Error("clock unavailable"));
    }
    const timer = setTimeout(fail, 5000);
    request.onupgradeneeded = () => request.result.createObjectStore("clock");
    request.onerror = request.onblocked = fail;
    request.onsuccess = () => {
      clearTimeout(timer);
      if (expired) request.result.close();
      else resolve(request.result);
    };
  });
}

function clockTransaction(db, mode, value) {
  return new Promise((resolve, reject) => {
    const tx = db.transaction("clock", mode);
    const clock = tx.objectStore("clock");
    const read = mode === "readonly" ? clock.get("revision") : null;
    // Keep the lock until the transaction really finishes, even on timeout.
    const timer = setTimeout(() => {
      try { tx.abort(); } catch { /* already committing */ }
    }, 5000);
    tx.onabort = () => {
      clearTimeout(timer);
      reject(new Error("clock aborted"));
    };
    tx.oncomplete = () => {
      clearTimeout(timer);
      resolve(read?.result);
    };
    if (!read) clock.put(value, "revision");
  });
}

function matchesRevision(raw, revision) {
  if (revision === clearing) throw new Error("reset interrupted");
  if (revision === null) return raw === null;
  return JSON.parse(raw)?.revision === revision;
}

// Notifications only wake a reader. Neither the event payload nor elapsed
// time proves freshness. The deadline can only reject, never permit a write.
function synchronizedRaw(revision) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => finish(null, new Error("stale history")), 3000);
    function finish(raw, error) {
      clearTimeout(timer);
      window.removeEventListener("storage", check);
      if (error) reject(error);
      else resolve(raw);
    }
    function check() {
      try {
        const raw = localStorage.getItem(storageKey);
        if (matchesRevision(raw, revision)) finish(raw);
      } catch (error) {
        finish(null, error);
      }
    }
    window.addEventListener("storage", check);
    check();
  });
}

function withStorageLock(write, mode = "write") {
  const clear = mode === "clear";
  // HTTP-only legacy browsers still support ordinary searches.
  if (!navigator.locks) return write(clear ? null : readHistory());
  return navigator.locks.request(storageKey, async () => {
    const db = await openHistoryClock();
    try {
      const previous = await clockTransaction(db, "readonly");
      // Explicit reset also works after an interrupted write left the
      // two stores out of sync. It never merges or sends cached data.
      const raw = clear ? localStorage.getItem(storageKey) : await synchronizedRaw(previous);
      const latest = clear ? null : readHistory(raw);
      if (mode === "read") return localStorage.getItem(storageKey) === raw && write(latest);
      const next = clear ? clearing : crypto.getRandomValues(new Uint32Array(4)).join("-");
      if (latest) latest.revision = next;

      // Fence stale readers BEFORE publishing to localStorage. No await
      // between the final snapshot check, write/readback and fetch start.
      await clockTransaction(db, "readwrite", next);
      let attempted = false, committed = false;
      try {
        if (!clear && localStorage.getItem(storageKey) !== raw) return false;
        attempted = true;
        // A stale empty renderer can skip removeItem entirely. Force a
        // real transition even if an older version left a null marker.
        if (clear && localStorage.getItem(storageKey) === null) {
          const empty = JSON.stringify({searches: []});
          localStorage.setItem(storageKey, empty);
          if (localStorage.getItem(storageKey) !== empty) return false;
        }
        committed = write(latest);
        if (clear && committed) await clockTransaction(db, "readwrite", null);
        return committed;
      } finally {
        // Quota failure, cancelled confirmation or invalidated draft.
        // Never certify a changed snapshot on an ambiguous failure.
        if (!committed && (!attempted || localStorage.getItem(storageKey) === raw)) {
          await clockTransaction(db, "readwrite", previous);
        }
      }
    } finally {
      db.close();
    }
  });
}

function needsRecovery(batch) {
  // Earlier versions stored gateway and malformed responses as zero-result
  // failures. A structured PubMed failure includes the server's limit.
  return batch.awaitingResponse || (batch.request_id && batch.state === "failed" &&
    !batch.limit && /^(?:missing_response|http_5[0-9]{2})$/.test(batch.reason));
}

function mergeBatches(saved, local) {
  const merged = new Map(saved.map(batch => [batch.batch_id, batch]));
  for (const batch of local) {
    const prior = merged.get(batch.batch_id);
    if (!prior || needsRecovery(prior)) merged.set(batch.batch_id, batch);
  }
  return [...merged.values()];
}

// Ordinary responses have no server-side recovery ID. Retain them in
// this page until a verified merge succeeds or the topic is reset.
const bufferedResults = new Map();

// A sibling can change the baseline without replacing this editor's input.
// Keep the version counter paired with its query for the next explicit save.
function adoptSaved(topic, record) {
  if (record.version > topic.version) {
    topic.version = record.version;
    topic.last = record.last;
  }
  topic.saved = record.saved;
  topic.savedVersion = record.savedVersion;
}

// Called under the storage lock. Stage saves and reservations together so
// failed writes cannot enroll a draft or leave a phantom batch in memory.
function storeTopic(latest, topic, changes, reservation) {
  if (drafts.get(topic.id) !== topic) return false;
  const saved = latest.searches.find(t => t.id === topic.id);
  if (!saved && (topic.saved || !changes)) return false;
  const local = bufferedResults.has(topic)
    ? mergeBatches(topic.batches, bufferedResults.get(topic)) : topic.batches;
  const batches = mergeBatches(saved?.batches || [], local);
  if (reservation) {
    if (batches.some(b => b.batch_id === reservation.batch_id ||
        b.request_id === reservation.request_id)) return false;
    batches.push(reservation);
  }
  const version = Math.max(saved?.version || 0, topic.version);
  if (saved) Object.assign(saved, changes, {batches, version});
  else latest.searches.push({id: topic.id, last: topic.last, ...changes, batches, version});
  store(latest);
  if (!persistent) return false;
  bufferedResults.delete(topic);
  state = latest;
  // A result-only write may see a sibling save before its storage event.
  // Compare the untouched editor input against what we actually committed.
  if (!changes) adoptSaved(topic, saved);
  Object.assign(topic, changes, {batches, version});
  listTopics();
  return true;
}

let resetEpoch = 0;
async function commitTopic(write, mode) {
  const epoch = resetEpoch;
  try {
    return await withStorageLock(latest => epoch === resetEpoch && write(latest), mode);
  } catch {
    find("#storage").textContent = "无法锁定或读取本机记录，请检查浏览器存储权限。";
    return false;
  }
}

async function flushResults(topic) {
  // Retrying storage must never repeat fetch. A prior save may have
  // drained the buffer, or reset may have invalidated the topic.
  await commitTopic(latest => bufferedResults.has(topic) && storeTopic(latest, topic));
  if (bufferedResults.has(topic)) {
    find("#storage").textContent = "检索结果暂存本页，等待本机记录同步，请先导出。";
  }
}

function recordBatch(topic, batch) {
  if (topic.saved && !batch.request_id && navigator.locks && drafts.get(topic.id) === topic) {
    const results = mergeBatches(bufferedResults.get(topic) || [], [batch]);
    bufferedResults.set(topic, results);
    topic.batches = mergeBatches(topic.batches, results);
    return flushResults(topic);
  }
  // Both confirmation and read-only recovery update the same batch ID.
  // Only explicitly saved topics participate in cross-tab storage.
  function update(latest) {
    if (drafts.get(topic.id) !== topic) return;
    topic.batches = mergeBatches(topic.batches, [batch]);
    if (topic.saved) return storeTopic(latest, topic);
    listTopics();
  }
  return topic.saved ? commitTopic(update) : update();
}

function refreshLive(restore = false) {
  // A BFCache resume rebuilds the draft objects but is not a reset.
  const retained = restore ? [...bufferedResults] : [];
  for (const controller of pending.values()) controller.abort();
  pending.clear();
  if (bufferedResults.size) find("#storage").textContent = "";
  bufferedResults.clear();
  state = load();
  resetSearch();
  for (const [prior, results] of retained) {
    const topic = drafts.get(prior.id);
    if (!topic) continue;
    bufferedResults.set(topic, results);
    topic.batches = mergeBatches(topic.batches, results);
    flushResults(topic);
  }
}

find("#reset").onclick = async () => {
  if (!confirm("清除当前浏览器的全部 PubMed 实查课题、草稿和检索记录？")) return;
  try {
    // Invalidate queued callbacks immediately, before waiting for other tabs.
    resetEpoch++;
    find("[role=status]").textContent = "";
    const removed = await withStorageLock(() => {
      localStorage.removeItem(storageKey);
      return localStorage.getItem(storageKey) === null;
    }, "clear");
    if (!removed) throw new Error("reset failed");
  } catch {
    find("#storage").textContent = "无法清除本机记录，请检查浏览器存储权限。";
    return;
  }
  persistent = true;
  find("#storage").textContent = "";
  refreshLive();
  find("[role=status]").textContent = "已清除本机实查记录。";
  find("#create-topic").focus();
};
window.addEventListener("storage", event => {
  if (event.storageArea !== localStorage || (event.key && event.key !== storageKey)) return;
  if (event.newValue === null) return refreshLive();

  // Ordinary saves in another tab must not cancel drafts or unrelated requests.
  state = load();
  for (const saved of state.searches) {
    const local = drafts.get(saved.id);
    if (!local) {
      drafts.set(saved.id, {...saved, input: saved.saved});
      continue;
    }
    const results = bufferedResults.get(local);
    if (results) {
      // Preserve uncommitted results through the view refresh. The
      // locked retry rechecks both the marker and saved topic identity.
      saved.batches = mergeBatches(saved.batches, results);
      flushResults(local);
    }
    if (pending.has(local)) {
      // Keep the in-flight query and draft, but not a stale save indicator.
      adoptSaved(local, saved);
      local.batches = mergeBatches(saved.batches, local.batches);
      if (local === current) displaySearch();
      continue;
    }
    const view = draftViews.get(local);
    const editing = !same(local.input, local.saved) ||
      (view?.edited && view.query !== local.saved?.query);
    Object.assign(local, saved);
    if (editing) {
      if (local === current) displaySearch();
      continue;
    }
    local.input = saved.saved;
    draftViews.delete(local);
    if (local === current) {
      for (const key of fields) find("#topic-" + key).value = local.input[key];
      showDraft();
      displaySearch();
    }
  }
  listTopics();
});
window.addEventListener("pageshow", event => { if (event.persisted) refreshLive(true); });

function validPmid(value) {
  return typeof value === "string" && /^[1-9]\d{0,11}$/.test(value);
}

function decodeResult(data) {
  const {state, items, limit, hit_count: hits, fetched_count: count} = data;
  if (data.source !== source || !["complete", "partial", "truncated"].includes(state) ||
      !Number.isInteger(limit) || limit < 1 || limit > 50 ||
      !Array.isArray(items) || items.length !== count || count > limit ||
      !(hits === null || (Number.isSafeInteger(hits) && hits >= count)) ||
      (state === "complete" && hits !== count) ||
      (state === "truncated" && !(hits > limit)) ||
      (state === "partial" && hits === 0)) throw new Error("invalid counts");

  // Copy only the agreed fields. Response data must never replace local provenance.
  const fields = ["pmid", "title", "authors", "journal", "year", "doi"];
  const records = items.map(item => {
    if (!validPmid(item.pmid) || !fields.every(key => typeof item[key] === "string") ||
        !item.title.trim()) throw new Error("missing record");
    return Object.fromEntries(fields.map(key => [key, item[key]]));
  });
  return {state, limit, hit_count: hits, fetched_count: count, items: records,
          unique_count: new Set(records.map(item => item.pmid)).size};
}

function failure(batch, status, reason, data) {
  const known = data?.source === source && data.state === "failed";
  batch.hit_count = known && Number.isSafeInteger(data.hit_count) && data.hit_count > 0
    ? data.hit_count : null;
  batch.fetched_count = 0;
  batch.unique_count = 0;
  if (known && Number.isInteger(data.limit) && data.limit > 0 && data.limit <= 50) batch.limit = data.limit;
  const messages = {403: "请重新核验 Zotero 目标或选择仅检索", 400: "输入无效，请检查检索式和日期", 429: "请求限流，请稍后重试",
    502: "上游服务异常", 504: "检索超时"};
  batch.reason = reason;
  batch.problem = "失败 · " + (/missing|invalid_response|incomplete/.test(reason) && status === 502
    ? "响应缺失或不完整" : messages[status] || "服务不可用，请稍后重试");
  batch.problem += " · 命中 " + (batch.hit_count ?? "未知") + " · 实取 0 条";
}

function unconfirmed(batch) {
  return {...batch, awaitingResponse: true, state: "incomplete", reason: "unconfirmed",
    problem: "检索响应待核，请核验批次状态"};
}

function confirmedFailure(data) {
  return data?.source === source && data.state === "failed" && data.fetched_count === 0 &&
    Array.isArray(data.items) && !data.items.length && Number.isInteger(data.limit) &&
    data.limit > 0 && data.limit <= 50 && typeof data.reason === "string" &&
    /^[a-z0-9_]{1,64}$/i.test(data.reason);
}

async function searchLive(topic, batch, save) {
  const plan = destination && !onlySearch.checked ? destination : null;
  if (plan) {
    batch.request_id = crypto.randomUUID();
    batch.connection_id = connection.connection_id;
  }
  const controller = new AbortController();
  pending.set(topic, controller);
  displaySearch("", false);
  // Reserve the ID only for saved topics. A reload can then recover a
  // response that the server accepted but the browser never received.
  if (!save && (!topic.saved || (!plan && !navigator.locks))) {
    return sendSearch(topic, batch, plan, controller);
  }

  const changes = save ? {saved: topic.input, savedVersion: batch.version, last: topic.last} : null;
  let sent;
  const readOnly = !changes && !plan;
  await commitTopic(latest => {
    if (plan && (!navigator.locks || destination !== plan || onlySearch.checked)) return;
    if (readOnly) {
      if (drafts.get(topic.id) !== topic || !latest.searches.some(t => t.id === topic.id)) return;
    } else if (!storeTopic(latest, topic, changes, plan ? unconfirmed(batch) : null)) return;
    // Start fetch before releasing the lock, but never hold it for the response.
    sent = sendSearch(topic, batch, plan, controller);
    return true;
  }, readOnly ? "read" : "write");
  if (sent) return sent;
  pending.delete(topic);
  if (current === topic) displaySearch("保存失败或批次未确认，未发送检索请求，请检查本机记录和同步目标");
}

async function sendSearch(topic, batch, plan, controller) {
  const timer = setTimeout(() => controller.abort(), 60000);
  try {
    const {query, start, end} = batch;
    const payload = {query, start, end};
    if (plan) Object.assign(payload, {
      topic_id: topic.id, preview_id: plan.preview_id, request_id: batch.request_id
    });
    const response = await fetch(plan ? "/api/pubmed/search-sync" : "/api/pubmed/search", {
      method: "POST", mode: "same-origin", credentials: plan ? "same-origin" : "omit", redirect: "error",
      cache: "no-store", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload), signal: controller.signal
    });
    const data = await response.json().catch(() => null);
    const reason = typeof data?.reason === "string" && /^[a-z0-9_]{1,64}$/i.test(data.reason)
      ? data.reason : "";
    if (response.status !== 200) {
      // The gateway may have lost a successful response. Only explicit
      // validation/authorization rejections or a PubMed failure are final.
      if (plan && ![400, 403].includes(response.status) && !confirmedFailure(data)) {
        batch = unconfirmed(batch);
      } else failure(batch, response.status, reason || "http_" + response.status, data);
    } else {
      try {
        Object.assign(batch, decodeResult(data), {reason});
        if (plan) receipts.set(batch.request_id, decodeSync(data.sync));
      } catch {
        if (plan) batch = unconfirmed(batch);
        else failure(batch, 502, "missing_response");
      }
    }
  } catch {
    if (plan) batch = unconfirmed(batch);
    else if (controller.signal.aborted) failure(batch, 504, "timeout");
    else failure(batch, 0, "network");
  } finally {
    clearTimeout(timer);
  }

  try {
    if (drafts.get(topic.id) !== topic) return;
    await recordBatch(topic, batch);
    // The response and request ID are durable for saved topics before
    // refreshing the consumed preview, even if that request never returns.
    if (plan && current === topic && destination === plan) {
      await loadConnection(topic, "", {}, batch.request_id);
    }
    if (plan) followReceipt(batch);
  } finally {
    pending.delete(topic);
    if (topic === current) displaySearch();
  }
}

function liveOutcome(batch) {
  const note = {
    complete: batch.hit_count ? "完成" : "无结果",
    truncated: "已截断，请缩小检索范围或分段检索",
    partial: "部分完成，题录未取全，请缩小范围重试"
  };
  return note[batch.state] + " · 上限 " + batch.limit + " 条 · 命中 " + (batch.hit_count ?? "未知") +
    " · 实取 " + batch.fetched_count + " 条 · 待筛 " + batch.unique_count + " 篇";
}

function appendCitation(row, paper) {
  const link = element("a", "PMID " + paper.pmid + " ↗");
  if (validPmid(paper.pmid)) link.href = "https://pubmed.ncbi.nlm.nih.gov/" + paper.pmid + "/";
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  row.append(element("strong", paper.title), element("p",
    [paper.authors, paper.journal, paper.year, paper.doi && "DOI " + paper.doi].filter(Boolean).join(" · ")),
    link, element("small", " · PubMed · 批次 " + paper.batch_ids.join("、")));
}

function csvObject(csv) {
  const url = URL.createObjectURL(new Blob([csv], {type: "text/csv;charset=utf-8"}));
  setTimeout(() => URL.revokeObjectURL(url), 30000);
  return url;
}

// Keep unsaved formatting, suggestions and undo local to this tab and topic.
const draftViews = new WeakMap();
function liveInput(input) {
  input.query = input.query.replace(/\r?\n/g, " ");
  input.name ||= input.query;
  const view = draftViews.get(current);
  // An unnamed manual draft uses the same normalized name before and after reload.
  if (view && input.query) {
    view.basis ??= input.name;
    input.basis = view.basis;
  }
  return input;
}

let generation;
function stopGeneration(message = "") {
  if (generation) {
    generation.controller.abort();
    clearTimeout(generation.timer);
    generation = null;
  }
  find("#generate").disabled = false;
  find("#cancel-generation").hidden = true;
  find("#generation-status").textContent = message;
}

function clearDraft() {
  invalidateConnection();
  receipts.clear();
  find("#z-receipt").replaceChildren();
  stopGeneration();
  for (const id of ["#suggestions", "#draft-note", "#query-preview", "#query-count"]) {
    find(id).replaceChildren();
  }
  find("#review").hidden = find("#suggestions").hidden = true;
}

function showDraft() {
  stopGeneration();
  if (!draftViews.has(current)) {
    const {query, name, basis} = current.input;
    draftViews.set(current, {query, name, basis: basis ?? (query ? name : null), open: !!query});
  }
  const view = draftViews.get(current);
  find("#topic-query").value = view.query;
  find("#topic-name").value = view.name;
  find("#review").hidden = !view.open;
  renderSuggestions(view);
  previewDraft();
}

function editDraft(target) {
  const view = draftViews.get(current);
  if (target.id === "topic-name") {
    if (view.topic !== undefined && view.topic !== target.value.trim()) {
      view.result = undefined;
      find("#suggestions").replaceChildren();
    }
    stopGeneration(generation ? "课题已变更，已取消生成。" : "");
  }
  view.name = find("#topic-name").value;
  view.query = find("#topic-query").value;
  if (target.id === "topic-query") {
    view.basis = view.query ? view.name.trim() || null : null;
    view.edited = true;
  }
  view.error = "";
}

function staleDraft(input) {
  return input.basis != null && input.basis !== input.name;
}

function previewDraft() {
  const view = draftViews.get(current);
  if (!view) return;
  const {query, start, end} = current.input;
  const invalid = searchForm.querySelector("input:invalid") || !!start !== !!end || start > end;
  find("#date-preview").textContent = "PubMed 建档日 · " +
    (invalid ? "请检查起止日期" : start ? start + " 至 " + end : "不限日期");
  const length = [...query].length;
  const count = find("#query-count");
  count.classList.toggle("over", length > 300);
  count.textContent = (view.partial ? "部分草稿 · 请核对遗漏和待确认项 · " : "") + length + " / 300 字" + (length > 300 ? " · 超限，请缩短" : "");
  find("#query-preview").textContent = query || "尚未填写检索式";
  find("#undo-query").hidden = !view.undo;
  const outdated = view.topic !== undefined && view.topic !== view.name.trim();
  find("#suggestions").hidden = !view.result || outdated;
  find("#generate").textContent = view.result?.state ? "重新生成检索式" : "智能体生成检索式";
  find("#draft-note").textContent = [view.error,
    staleDraft(current.input) || outdated ? "课题已变更，请复核旧稿或重新生成。" : ""
  ].filter(Boolean).join(" ");
}

function confirmDraft() {
  return !staleDraft(current.input) || confirm("课题已变更。已核对旧稿，仍按当前检索式检索？");
}

function replaceQuery(view, query) {
  if (view.query && view.query !== query) {
    if (!confirm("替换当前检索式？可撤销本次替换。")) return false;
    view.undo = {query: view.query, basis: view.basis, partial: view.partial};
  }
  view.error = "";
  view.partial = false;
  view.query = query;
  view.basis = view.name.trim();
  view.edited = false;
  find("#topic-query").value = query;
  return true;
}

// Validation only: these pairs already occur in guest_agent, its term
// checks and the browser fixtures. Never supply a missing term or synonym.
const checkedPhrases = new Map([
  ["噪声", ["noise"]],
  ["听力损失", ["hearing loss", "hearing impairment"]],
  ["睡眠", ["sleep", "slumber"]],
  ["儿童", ["children", "child"]],
  ["炎症性肠病", ["inflammatory bowel disease", "IBD"]],
  ["生活质量", ["quality of life"]],
  ["非小细胞肺癌", ["non-small cell lung cancer"]],
  ["不孕症", ["infertility"]],
  ["睡眠不足", ["insufficient sleep"]],
  ["无症状感染", ["asymptomatic infection"]],
  ["non-invasive ventilation", ["non-invasive ventilation"]]
]);

function verifiedTerms(source) {
  const exact = checkedPhrases.get(source);
  if (exact) return exact;
  for (const terms of checkedPhrases.values()) {
    if (terms.some(term => term.toLowerCase() === source.toLowerCase())) return terms;
  }
  // The local helper also echoes unknown English phrases. Only trust a
  // single complete vocabulary match, never a substring or fallback.
  const local = suggestPubMed(source);
  const [entry] = local.concepts;
  if (!local.unresolved.length && local.concepts.length === 1 && entry.source === source) return entry.terms;
  return [];
}

// A short reference such as a numbered item may be left for clarification.
// Its shape alone never qualifies it for insertion into the query.
function referenceLabel(text) {
  return /^(?:[甲乙丙丁戊己庚辛壬癸A-Z]|[A-Z]?\d+)项?$/u.test(text);
}

function clearPartialScope(topic, concepts, unresolved, verified) {
  // Even a grounded label can contain a postposed instruction. Leave weak
  // affixes inside intact terms (e.g. 睡眠不足) to the existing grounder.
  if (unresolved.some(note => note.includes("否定范围不明确")) ||
      /除\s*外|[以之]\s*外|勿纳入|过滤掉|\b(?:excluded|omitted|removed|except|leave\s+out|other\s+than)\b/i.test(topic)) return false;

  // A dictionary recovery can make the object of an unknown instruction
  // look like a core. Require neutral text before each source in topic order.
  const neutral = /^(?:[\s,，。？！?!、:：;；()（）.]|是否|如何|对于|关于|之间|影响|关系|相关性?|作用|以及|研究|的|对|与|和|及|在|\b(?:what|how|does|effects?|impact|association|relationship|between|and|of|on|in|with|for|to|the|is|are)\b)*$/i;
  let offset = 0;
  for (const {source, role} of concepts) {
    const start = topic.indexOf(source, offset);
    if (start < 0) return false;
    const before = topic.slice(offset, start);
    const explicitExclusion = role === "excluded" && /^[\s,，、]*(?:排除|剔除|without|excluding)\s*$/i.test(before);
    if (!neutral.test(before) && !explicitExclusion) return false;
    // Position only determines the gap. Even the first member can be a
    // complete instruction mislabeled as a core by the model.
    if (offset && !before.trim()) return false;
    if (!verified.get(source).length && !referenceLabel(source)) return false;
    offset = start + source.length;
  }

  // Apply the same boundary to an omitted member as to a labeled one.
  const tail = topic.slice(offset).trim();
  const omission = unresolved.find(note => note.startsWith("未覆盖「"));
  if (!omission) return neutral.test(tail);
  const extra = tail.match(/^(?:以及|与|和|及|and\b)\s*(.+?)\s*[。？！?!.]*$/i)?.[1];
  return !!extra && omission.startsWith("未覆盖「" + extra + "」") &&
    (referenceLabel(extra) || verifiedTerms(extra).length > 0) &&
    !/除|不|未|非|无|忽略|避免|去掉|\b(?:not?|non|without|except|exclu\w*|omit\w*)\b/i.test(extra);
}

function partialChoices(view) {
  const {concepts, unresolved, state} = view.result;
  if (state !== "clarify") return [];
  const verified = new Map(concepts.map(({source}) => [source, verifiedTerms(source)]));
  if (!clearPartialScope(view.topic, concepts, unresolved, verified)) return [];
  // Compare full alias sets on both sides, even when the model returned
  // different synonyms. Keep the original groups untouched for the editor.
  const key = word => word.trim().toLowerCase().replace(/\s+/g, " ");
  const conflictKeys = (source, terms) => [source, ...terms, ...verified.get(source)].map(key);
  const blocked = new Set(concepts.filter(c => c.role !== "core")
    .flatMap(c => conflictKeys(c.source, c.terms)));
  return concepts.filter(({source, terms, role}) => role === "core" && view.topic.includes(source) &&
    !/^[A-Z]{2,8}$/.test(source) && terms.length &&
    !conflictKeys(source, terms).some(word => blocked.has(word)) &&
    terms.every(term => verified.get(source).some(word => key(word) === key(term)) &&
      /^[A-Za-z0-9][A-Za-z0-9 /'-]{0,79}$/.test(term) &&
      /[A-Za-z]/.test(term) && !/\b(and|or|not)\b/i.test(term)));
}

function partialEditor(panel, view, choices) {
  const apply = action("用所选词组填入部分草稿", () => {
    if (draftViews.get(current) !== view || view.topic !== view.name.trim() || !apply.isConnected) return;
    const selected = choices.filter((_, index) => boxes[index].checked);
    if (!selected.length) return;
    const query = selected.map(({terms}) => {
      const parts = terms.map(term => '"' + term + '"[tiab]');
      return parts.length === 1 ? parts[0] : "(" + parts.join(" OR ") + ")";
    }).join(" AND ");
    if (!replaceQuery(view, query)) return;
    view.partial = true;
    current.input = readInput();
    displaySearch("", false);
    find("#topic-query").focus();
  });
  apply.type = "button";
  apply.disabled = true;
  panel.append(element("h3", "在本机补稿 · 原题：" + view.topic),
    element("p", "仅加入勾选的核心组，在题名或摘要中匹配。组内用 OR，组间用 AND。部分草稿可能遗漏条件，请对照上方待确认项再编辑。"));
  const boxes = choices.map(({source, terms}) => {
    const label = element("label", "");
    label.className = "check";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.onchange = () => { apply.disabled = !boxes.some(item => item.checked); };
    label.append(box, source + " · " + terms.join(" OR "));
    panel.append(label);
    return box;
  });
  panel.append(apply);
}

function renderSuggestions(view) {
  const panel = find("#suggestions");
  panel.replaceChildren();
  if (!view.result) return;
  const {concepts, candidates, unresolved} = view.result;
  const agent = !!view.result.state;
  const roles = {core: "核心", optional: "可选", excluded: "排除", uncertain: "待确认"};
  panel.append(element("h3", agent ? "智能体建议 · 请核对" : "本机规则辅助 · 未使用智能体"),
    element("p", "请核对原意、否定和遗漏。未验证 MeSH、语法或命中数。"), element("p", "OR 匹配任一同义词，AND 要求各组同时出现，可能漏掉未提及某组的文献。"));
  for (const {source, terms, reason, role} of concepts) {
    const row = element("p", "");
    row.append(element("strong", agent ? roles[role] + " · " + source : source), " → " + (terms.join(" OR ") || "未列对应词") + " · " + reason);
    panel.append(row);
  }
  if (agent) {
    const check = element("details", "");
    check.append(element("summary", "对照本机规则词表（仅供参考）"));
    const local = suggestPubMed(view.topic);
    for (const c of local.concepts) check.append(element("p", c.source + " → " + c.terms.join(" OR ")));
    if (!local.concepts.length) check.append(element("p", "词表暂无匹配。"));
    if (local.unresolved.length) check.append(element("p", "规则待确认：" + local.unresolved.join("、")));
    panel.append(check);
  }
  if (unresolved.length || !candidates.length) {
    const warning = element("p", (unresolved.length ? "待确认：" + unresolved.map(word => agent ? word :
      word + (concepts.some(c => c.source === word) ? "（已纳入）" : "（未纳入）")).join("、") : "") +
      (!candidates.length ? " 暂无可靠建议，原稿保留。" : "") + " 请在课题中补词后重新生成，或直接修改检索式。");
    warning.className = "uncertain";
    panel.append(warning);
  }
  const choices = partialChoices(view);
  if (choices.length) partialEditor(panel, view, choices);
  const labels = {recommended: "推荐", broader: "拓宽", narrower: "收窄"};
  for (const {kind, query, reason} of candidates) {
    const card = element("article", "");
    const button = action("采用" + labels[kind] + "式", () => {
      if (!replaceQuery(view, query)) return;
      current.input = readInput();
      displaySearch("", false);
      find("#topic-query").focus();
    });
    button.type = "button";
    card.append(element("strong", labels[kind]), element("p", query), element("p", reason), button);
    panel.append(card);
  }
}

find("#manual").onclick = () => {
  stopGeneration();
  const view = draftViews.get(current);
  view.open = true;
  view.error = "";
  view.result = view.topic = undefined;
  showDraft();
  find("#topic-query").focus();
};

find("#rules").onclick = () => {
  stopGeneration();
  const view = draftViews.get(current);
  const topic = view.name.trim();
  if (!topic) {
    view.error = "请先填写课题，或选择手动编写。";
    previewDraft();
    find("#topic-name").focus();
    return;
  }
  let result;
  try {
    result = suggestPubMed(topic);
  } catch {
    view.error = "生成失败，原稿保留。请重试或手动编写。";
    previewDraft();
    return;
  }
  const first = result.candidates[0];
  if (first && !replaceQuery(view, first.query)) return;
  Object.assign(view, {topic, result, open: true, error: ""});
  current.input = readInput();
  showDraft();
  displaySearch("", false);
  find("#suggestions").focus();
};

find("#undo-query").onclick = () => {
  const view = draftViews.get(current);
  if (view.edited && !confirm("撤销替换会丢弃后续手改，继续？")) return;
  Object.assign(view, view.undo, {undo: null, edited: true});
  find("#topic-query").value = view.query;
  current.input = readInput();
  displaySearch("", false);
  find("#topic-query").focus();
};

find("#cancel-generation").onclick = () => {
  stopGeneration("已取消生成，原稿保留。");
  find("#generate").focus();
};

async function readSuggestion(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8", {fatal: true});
  let bytes = 0, json = "";
  while (true) {
    const {done, value} = await reader.read();
    if (done) break;
    bytes += value.byteLength;
    if (bytes > 65536) throw new Error("oversized response");
    json += decoder.decode(value, {stream: true});
  }
  return decodeSuggestion(JSON.parse(json + decoder.decode()));
}

find("#generate").onclick = async () => {
  if (generation) return;
  const view = draftViews.get(current);
  const topic = view.name.trim();
  const body = JSON.stringify({topic});
  if (!topic || [...topic].length > 300 || new TextEncoder().encode(body).length > 4096) {
    view.error = topic ? "课题过长，请缩短至 300 字以内再生成。" : "请先填写课题，或选择手动编写。";
    previewDraft();
    find("#topic-name").focus();
    return;
  }
  const controller = new AbortController();
  const request = {controller};
  generation = request;
  const messages = {403: "请重新核验 Zotero 目标或选择仅检索", 400: "请检查课题输入", 403: "请求来源未获允许", 429: "智能体繁忙",
    502: "智能体返回的建议无效", 503: "智能体未配置或暂不可用", 504: "生成超时"};
  function fail(reason) {
    if (generation !== request) return;
    const focus = document.activeElement === find("#cancel-generation");
    stopGeneration();
    if (focus) find("#generate").focus();
    view.error = reason + "，生成未成功，原稿保留。请重试、使用本机规则辅助或手动编写。";
    previewDraft();
  }
  request.timer = setTimeout(() => fail(messages[504]), 120000);
  view.error = "";
  view.result = view.topic = undefined;
  previewDraft();
  find("#generate").disabled = true;
  find("#cancel-generation").hidden = false;
  find("#generation-status").textContent = "智能体正在生成并校核建议…";
  find("#cancel-generation").focus();
  let response, result;
  try {
    response = await fetch("/api/pubmed/suggest", {
      method: "POST", mode: "same-origin", credentials: "omit", redirect: "error",
      cache: "no-store", headers: {"Content-Type": "application/json"},
      body, signal: controller.signal
    });
    if (response.status !== 200) return fail(messages[response.status] || "智能体不可用");
    result = await readSuggestion(response);
  } catch {
    return fail(response ? messages[502] : "连接中断");
  }
  if (generation !== request) return;
  const focus = document.activeElement === find("#cancel-generation");
  const first = result.candidates.find(c => c.kind === "recommended");
  // Never replace even an intentionally cleared edit on asynchronous completion.
  const fill = first && !view.query && !view.edited;
  if (fill) replaceQuery(view, first.query);
  Object.assign(view, {topic, result, open: true});
  current.input = readInput();
  showDraft();
  displaySearch("", false);
  find("#generation-status").textContent = !first ? "请补充课题，原稿保留。" :
    fill ? "推荐式已填入，请核对后再确认检索。" : "建议已更新，原稿保留。可选择下方检索式替换。";
  if (focus) find("#suggestions").focus();
};

function recentDates() {
  const now = new Date();
  const y = now.getFullYear(), m = now.getMonth(), d = now.getDate();
  const format = (year, day) => [year, m + 1, day].map(n => String(n).padStart(2, "0")).join("-");
  find("#topic-start").value = format(y - 2, Math.min(d, new Date(y - 2, m + 1, 0).getDate()));
  find("#topic-end").value = format(y, d);
}

find("#date-recent").onclick = () => {
  recentDates();
  current.input = readInput();
  displaySearch("", false);
};
find("#date-all").onclick = () => {
  find("#topic-start").value = find("#topic-end").value = "";
  current.input = readInput();
  displaySearch("", false);
};

// Keep empty positions for unrestricted batches and align dates with batch_ids.
function citationDates(paper, batches) {
  const rows = batches.filter(b => paper.batch_ids.includes(b.batch_id));
  return Object.fromEntries(["date_basis", "start", "end"].map(key =>
    [key, rows.map(b => b[key]).join("|")]));
}

const zotero = document.documentElement.dataset.zotero === "1" && !!crypto.randomUUID;
if (zotero && ["#zotero-connected", "#zotero-error"].includes(location.hash)) {
  find("aside").textContent = (location.hash === "#zotero-connected" ?
    "已授权，请返回原窗口核验文库并选择分类。" : "已取消或授权未完成，可返回原窗口重试或仅检索。");
}
const onlySearch = find("#z-only");
let connection, destination, unverifiedRequest, connectionEpoch = 0;
const receipts = new Map();
const checking = new Set();

async function zoteroPost(path, body) {
  const response = await fetch("/api/zotero/" + path, {
    method: "POST", mode: "same-origin", credentials: "same-origin", redirect: "error",
    cache: "no-store", headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body), signal: AbortSignal.timeout(30000)
  });
  if (!response.ok) throw new Error("Zotero unavailable");
  return response.json();
}

function showDestination() {
  onlySearch.parentElement.hidden = !destination;
  find("#z-target").textContent = !destination ? "仅检索 · 未核验已开启的 Zotero 目标" :
    (onlySearch.checked ? "本次仅检索，不同步至 " : "确认检索后，实取题录将同步至 ") +
    connection.account + " · " + destination.collection + "（待筛，不代表收录）";
}
onlySearch.onchange = showDestination;

function invalidateConnection() {
  connectionEpoch++;
  connection = destination = unverifiedRequest = null;
  find("#z-options").hidden = find("#z-disconnect").hidden = true;
  find("#z-choice").replaceChildren();
  find("#z-alias").value = "";
  find("#z-status").textContent = "";
  showDestination();
}

async function loadConnection(topic, operation = "", settings = {}, freshRequest) {
  if (!zotero) return;
  invalidateConnection();
  unverifiedRequest = freshRequest;
  displaySearch();
  const epoch = connectionEpoch;
  const topic_id = topic.id;
  find("#z-settings").hidden = find("#z-plan").hidden = false;
  find("#z-status").textContent = "正在核验个人文库…";
  find("#z-connect").disabled = find("#z-refresh").disabled = true;
  try {
    if (operation) await zoteroPost(operation, settings);
    if (epoch !== connectionEpoch) return;
    const info = await zoteroPost("connection", {topic_id});
    if (epoch !== connectionEpoch) return;
    if (info.connected !== true || !info.account || !info.connection_id) {
      const notes = {cancelled: "已取消授权", expired: "授权已过期", revoked: "授权已撤销", error: "授权失败"};
      find("#z-status").textContent = (notes[info.state] || "未连接") + "，可继续仅检索。";
      return;
    }
    connection = info;
    find("#z-disconnect").hidden = find("#z-options").hidden = false;
    const select = find("#z-choice");
    select.add(new Option("创建待筛分类", ""));
    for (const {ref, name} of info.collections || []) select.add(new Option(name, ref));
    select.value = info.collection_ref || "";
    if (select.selectedIndex < 0) select.selectedIndex = 0;
    select.onchange();
    find("#z-status").textContent = "已连接个人文库 · " + info.account;
    const plan = await zoteroPost("preview", {topic_id});
    if (epoch !== connectionEpoch) return;
    if (plan.enabled === true && plan.collection && plan.preview_id &&
        plan.connection_id === info.connection_id) {
      destination = plan;
      find("#z-status").textContent += " · 已开启 · " + plan.collection;
    } else find("#z-status").textContent += " · 本课题未开启";
  } catch {
    if (epoch !== connectionEpoch) return;
    find("#z-status").textContent = "操作或核验未完成，请重新核验。当前仅检索。";
  } finally {
    if (epoch === connectionEpoch) {
      find("#z-connect").hidden = !!connection;
      find("#z-connect").disabled = find("#z-refresh").disabled = false;
      showDestination();
      displaySearch();
    }
  }
}

find("#z-choice").onchange = () => { find("#z-new").hidden = !!find("#z-choice").value; };
find("#z-refresh").onclick = () => loadConnection(current);
find("#z-connect").onclick = async () => {
  const popup = window.open("about:blank", "_blank");
  const status = find("#z-status");
  if (!popup) {
    status.textContent = "请允许授权弹窗后再试。";
    return;
  }
  popup.opener = null;
  const epoch = connectionEpoch;
  find("#z-connect").disabled = true;
  try {
    const {authorize_url} = await zoteroPost("connect", {});
    const url = new URL(authorize_url, location.origin);
    if (epoch !== connectionEpoch || popup.closed || !authorize_url ||
        url.origin !== "https://www.zotero.org" || url.username || url.password ||
        url.pathname !== "/oauth/authorize" || !url.searchParams.get("oauth_token")) {
      throw new Error("invalid authorization");
    }
    popup.location.replace(url.href);
    status.textContent = "请在新窗口完成或取消授权，返回后点击核验连接。";
  } catch {
    popup.close();
    if (epoch === connectionEpoch) status.textContent = "授权未完成，请核验连接或重试。";
  } finally {
    if (epoch === connectionEpoch) find("#z-connect").disabled = false;
  }
};
find("#z-disconnect").onclick = () => {
  if (connection && confirm("断开此个人文库并停止同步？已写入的题录将保留。")) {
    loadConnection(current, "disconnect", {connection_id: connection.connection_id});
  }
};
function changeSync(enabled) {
  if (!connection) return;
  const body = {topic_id: current.id, connection_id: connection.connection_id, enabled};
  if (enabled) {
    const ref = find("#z-choice").value;
    if (ref) body.collection_ref = ref;
    else {
      body.alias = find("#z-alias").value.trim();
      if (!body.alias) {
        find("#z-status").textContent = "请填写新分类别名或选择已有分类。";
        find("#z-alias").focus();
        return;
      }
    }
  }
  loadConnection(current, "settings", body);
}
find("#z-enable").onclick = () => changeSync(true);
find("#z-disable").onclick = () => changeSync(false);

function decodeSync(sync) {
  const keys = ["created", "reused", "review", "failed", "retryable"];
  if (!["skipped", "pending", "complete", "partial", "failed"].includes(sync?.state) ||
      !keys.every(k => Number.isSafeInteger(sync[k]) && sync[k] >= 0 && sync[k] <= 50) ||
      sync.retryable > sync.failed) return null;
  return Object.fromEntries(["state", ...keys].map(k => [k, sync[k]]));
}

async function followReceipt(batch) {
  const id = batch.request_id;
  const epoch = connectionEpoch;
  for (const delay of [500, 1000, 2000, 4000, 8000, 15000]) {
    if (receipts.get(id)?.state !== "pending") break;
    await new Promise(resolve => setTimeout(resolve, delay));
    if (epoch !== connectionEpoch || connection?.connection_id !== batch.connection_id ||
        checking.has(id) || receipts.get(id)?.state !== "pending") return;
    try {
      const data = await zoteroPost("status", {request_id: id});
      if (epoch !== connectionEpoch || checking.has(id) || receipts.get(id)?.state !== "pending") return;
      receipts.set(id, decodeSync(data.sync));
      displaySearch();
    } catch {
      return; // Keep the manual status control available.
    }
  }
}

function restoreResponse(batch, {status, response}) {
  const restored = {...batch, problem: "", reason: response.reason};
  if (status === 200) Object.assign(restored, decodeResult(response));
  else if (confirmedFailure(response)) {
    restored.state = "failed";
    failure(restored, status, response.reason, response);
  } else throw new Error("Unconfirmed search response");
  delete restored.awaitingResponse;
  return restored;
}

function renderReceipt(container, batch) {
  if (container.id === "z-receipt") container.replaceChildren();
  if (!batch?.request_id) return;
  if (!connection || connection.connection_id !== batch.connection_id) {
    if (container.id === "z-receipt" && batch.request_id === unverifiedRequest) {
      container.textContent = "Zotero · 本轮同步结果待核，请核验原连接。";
    }
    return;
  }
  const id = batch.request_id;
  const sync = receipts.get(id);
  const states = {skipped: "未同步", pending: "处理中", complete: "完成", partial: "部分完成", failed: "失败"};
  const box = element("div", "");
  box.className = "sync-result";
  box.dataset.request = id;
  box.append(element("strong", "Zotero · " + (sync ? states[sync.state] : "请核验同步状态")),
    element("p", "批次 " + batch.batch_id + " · 实取 " + (batch.fetched_count ?? "未知") +
      (sync ? " · 新建 " + sync.created + " · 复用 " + sync.reused + " · 待核 " + sync.review +
        " · 失败 " + sync.failed + "（可重试 " + sync.retryable + "）" : "")));
  const controls = element("div", "");
  controls.className = "draft-actions";
  for (const op of ["status", "retry"]) {
    if (op === "retry" && !(destination && sync?.retryable)) continue;
    const button = action(op === "status" ? "核验批次状态" : "重试失败项", async event => {
      if (event.detail > 1 || checking.has(id) || !button.isConnected ||
          connection?.connection_id !== batch.connection_id) return;
      checking.add(id);
      const epoch = connectionEpoch;
      const copies = [...document.querySelectorAll(".sync-result")].filter(node => node.dataset.request === id);
      for (const copy of copies) {
        copy.setAttribute("aria-busy", "true");
        for (const control of copy.querySelectorAll("button")) control.disabled = true;
      }
      const topic = current;
      const recover = op === "status" && needsRecovery(batch);
      try {
        const data = await zoteroPost(op, {request_id: id, ...(recover ? {recover: true} : {})});
        if (epoch !== connectionEpoch) return;
        if (recover) {
          await recordBatch(topic, restoreResponse(batch, data));
          if (epoch !== connectionEpoch) return;
        }
        receipts.set(id, decodeSync(data.sync));
      } catch {
        if (epoch === connectionEpoch) receipts.delete(id);
      } finally {
        checking.delete(id);
        // Another tab or the recovery above can replace this object. Read
        // the same batch that history and both CSV exports now use.
        const latest = topic.batches.find(row => row.request_id === id);
        if (current === topic && latest && connection?.connection_id === latest.connection_id) {
          if (receipts.get(id)?.state === "pending") followReceipt(latest);
          if (recover) displaySearch();
          else {
            for (const copy of document.querySelectorAll(".sync-result")) {
              if (copy.dataset.request !== id) continue;
              const parent = copy.parentElement;
              const next = document.createDocumentFragment();
              renderReceipt(next, latest);
              const focus = copy === box && document.activeElement === document.body;
              copy.replaceWith(next);
              if (focus) parent.querySelector(".sync-result button")?.focus();
            }
          }
        }
      }
    });
    button.disabled = checking.has(id);
    controls.append(button);
  }
  box.append(controls);
  container.append(box);
}
