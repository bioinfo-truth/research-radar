"use strict";

// This adapter is bundled only for the same-origin page.
const live = true;
const source = "PubMed";
const storageKey = "research-radar-guest-pubmed-v1";
const find = selector => document.querySelector(selector);
const pending = new Map();
let persistent = true;

function store(next) {
  try {
    localStorage.setItem(storageKey, JSON.stringify(next));
    persistent = true;
    find("#storage").textContent = "";
  } catch {
    persistent = false;
    find("#storage").textContent = "保存失败，最新记录仅在本页有效，请先导出。";
  }
}

function load() {
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey));
    if (Array.isArray(saved?.searches)) return saved;
  } catch {
    persistent = false;
    find("#storage").textContent = "无法读取本机记录。";
  }
  return {searches: []};
}

let state = load();

function refreshLive() {
  for (const controller of pending.values()) controller.abort();
  pending.clear();
  state = load();
  resetSearch();
}

find("#reset").onclick = () => {
  if (!confirm("清除当前浏览器的全部 PubMed 实查课题、草稿和检索记录？")) return;
  try {
    localStorage.removeItem(storageKey);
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
    if (pending.has(local)) continue;
    const editing = !same(local.input, local.saved);
    Object.assign(local, saved);
    if (editing) continue;
    local.input = saved.saved;
    if (local === current) {
      for (const key of fields) find("#topic-" + key).value = local.input[key];
      displaySearch();
    }
  }
  listTopics();
});
window.addEventListener("pageshow", event => { if (event.persisted) refreshLive(); });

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
  const messages = {400: "输入无效，请检查检索式和日期", 429: "请求限流，请稍后重试",
    502: "上游服务异常", 504: "检索超时"};
  batch.reason = reason;
  batch.problem = "失败 · " + (/missing|invalid_response|incomplete/.test(reason) && status === 502
    ? "响应缺失或不完整" : messages[status] || "服务不可用，请稍后重试");
  batch.problem += " · 命中 " + (batch.hit_count ?? "未知") + " · 实取 0 条";
}

async function searchLive(topic, batch) {
  const controller = new AbortController();
  pending.set(topic, controller);
  displaySearch("", false);
  const timer = setTimeout(() => controller.abort(), 60000);
  try {
    const {query, start, end} = batch;
    const response = await fetch("/api/pubmed/search", {
      method: "POST", mode: "same-origin", credentials: "omit", redirect: "error",
      cache: "no-store", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({query, start, end}), signal: controller.signal
    });
    const data = await response.json().catch(() => null);
    const reason = typeof data?.reason === "string" && /^[a-z0-9_]{1,64}$/i.test(data.reason)
      ? data.reason : "";
    if (response.status !== 200) {
      failure(batch, response.status, reason || "http_" + response.status, data);
    } else {
      try {
        Object.assign(batch, decodeResult(data), {reason});
      } catch {
        failure(batch, 502, "missing_response");
      }
    }
  } catch {
    if (controller.signal.aborted) failure(batch, 504, "timeout");
    else failure(batch, 0, "network");
  } finally {
    clearTimeout(timer);
    pending.delete(topic);
  }
}

function liveOutcome(batch) {
  const note = {
    complete: batch.hit_count ? "完成" : "无结果",
    truncated: "已截断，请缩小检索范围或分段检索",
    partial: "部分完成，题录未取全，请缩小范围重试"
  };
  return note[batch.state] + " · 命中 " + (batch.hit_count ?? "未知") +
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
