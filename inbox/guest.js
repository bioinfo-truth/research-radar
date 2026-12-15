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

function store(next) {
  next.generation = crypto.getRandomValues(new Uint32Array(4)).join("-");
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
    select.selectedIndex = index;
    article.querySelector("form").onsubmit = event => {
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
  }
  showReceipt();
}

function showReceipt() {
  detail.replaceChildren();
  detail.hidden = !location.hash;
  if (detail.hidden) return;
  const current = Array.from(document.querySelectorAll("article a"))
    .some(link => link.hash === location.hash);
  if (current) {
    detail.append(clone(location.hash.slice(1).split("/")[0]));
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
  error.textContent = "";
  register.reset();
  find("#register").open = false;
  save("已恢复初始合成样例。");
  window.scrollTo(0, 0);
};

function refresh() {
  if (persistent) state = load();
  render();
}

window.addEventListener("hashchange", showReceipt);
window.addEventListener("storage", event => {
  if (!event.key || event.key === storageKey) refresh();
});
window.addEventListener("pageshow", event => { if (event.persisted) refresh(); });
render();
