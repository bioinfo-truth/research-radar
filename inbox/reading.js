// Progressive enhancement. All edit commands submit the server-rendered forms.
(() => {
  const reader = document.querySelector(".reader");
  const detail = reader.querySelector(".reading");
  const list = reader.querySelector(".inbox");
  const links = [...list.querySelectorAll(".candidate a")];
  const papers = [...detail.querySelectorAll(".paper")];
  const previousButton = detail.querySelector('[data-key="k"]');
  const nextButton = detail.querySelector('[data-key="j"]');
  const batch = document.querySelector("#batch");
  const boxes = [...list.querySelectorAll("input[form=batch]")];
  const search = document.querySelector("#commands");
  const preview = document.querySelector("#preview");
  const query = search.querySelector("input");
  const narrow = matchMedia("(max-width: 960px)");
  const {topic, context} = reader.dataset;
  const origin = new URL(context, location.href).searchParams.get("origin");
  let index = -1;

  function load(id) {
    try {
      return JSON.parse(sessionStorage.getItem("reading:" + id)) || {};
    } catch {
      return {};
    }
  }

  function save() {
    if (document.querySelector(".notice.error")) return;
    // Save section names only. Optional sections can change order between visits.
    const opened = papers[index]?.querySelectorAll("details[data-section][open]") || [];
    const state = {context, work: links[index]?.hash, list: list.scrollTop,
      sections: Array.from(opened, section => section.dataset.section),
      detail: detail.scrollTop, top: scrollY};
    try {
      sessionStorage.setItem("reading:" + topic, JSON.stringify(state));
    } catch {
      // Explicit links still work when tab storage is disabled.
    }
  }

  function resumeLinks() {
    const rows = document.querySelectorAll(".overview tbody th a");
    for (const [n, link] of reader.querySelectorAll(".topics [data-topic]").entries()) {
      if (origin && link.dataset.topic === topic) continue;
      const {context} = load(link.dataset.topic);
      if (typeof context === "string" && context.startsWith("/?")) {
        link.href = context;
        if (rows[n]) rows[n].href = context;
      }
    }
  }

  function select(next, navigate = true) {
    if (!links[next]) return;
    if (index >= 0) {
      papers[index].hidden = true;
      links[index].removeAttribute("aria-current");
    }
    index = next;
    previousButton.disabled = index === 0;
    nextButton.disabled = index === links.length - 1;
    papers[index].hidden = false;
    links[index].setAttribute("aria-current", "true");
    detail.scrollTop = 0;
    if (navigate) {
      history.replaceState(null, "", location.pathname + location.search + links[index].hash);
      links[index].scrollIntoView({block: "nearest"});
      detail.focus({preventScroll: true});
      if (narrow.matches) detail.scrollIntoView();
      save();
    }
  }

  const previous = load(topic);
  const same = previous.context === context;
  // Page anchors such as #candidates move the viewport without selecting a paper.
  const hash = /^#work-[0-9]+$/.test(location.hash) ? location.hash : previous.work;
  const initial = links.findIndex(link => link.hash === hash);
  papers.forEach(paper => { paper.hidden = true; });
  select(Math.max(0, initial), false);
  const restoring = same && initial >= 0 && previous.work === hash;
  if (restoring && Array.isArray(previous.sections)) {
    for (const section of papers[initial].querySelectorAll("details[data-section]")) {
      section.open = previous.sections.includes(section.dataset.section);
    }
  }
  links.forEach((link, n) => link.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    select(n);
  }));
  window.addEventListener("hashchange", () => {
    select(links.findIndex(link => link.hash === location.hash));
  });
  window.addEventListener("pagehide", save);
  window.addEventListener("pageshow", event => {
    resumeLinks();
    boxes.forEach(box => { box.checked = false; });
    updateBatch();
    // A back/forward cache hit already has the live selection and expanded sections.
    if (event.persisted) return;
    if (restoring) {
      list.scrollTop = previous.list;
      detail.scrollTop = previous.detail;
      if (!document.querySelector(".notice") && (!location.hash || location.hash === previous.work))
        scrollTo(0, previous.top);
    } else if (location.hash.startsWith("#work-") && initial >= 0) {
      detail.scrollIntoView({block: "nearest"});
    }
  });

  function updateBatch() {
    if (!batch) return;
    const selected = boxes.filter(box => box.checked).map(box => "#" + box.value.split(".")[1]);
    batch.querySelector("output").textContent = selected.length ?
      "已选 " + selected.length + " 篇 · " + selected.join("、") : "勾选后批量处理";
    for (const button of batch.querySelectorAll("button")) button.disabled = !selected.length;
  }
  boxes.forEach(box => box.addEventListener("change", updateBatch));

  function commands() {
    const paper = papers[index];
    const actions = new Map();
    if (index > 0) actions.set("k", ["上一篇", () => select(index - 1)]);
    if (index + 1 < links.length) actions.set("j", ["下一篇", () => select(index + 1)]);
    if (paper) actions.set(" ", ["预览", () => {
      const body = preview.querySelector("div");
      body.replaceChildren();
      for (const node of paper.querySelectorAll("h3,.metadata,.recommendation p,.path,.abstract,.decision")) {
        const p = document.createElement("p");
        p.textContent = node.textContent;
        body.append(p);
      }
      preview.showModal();
    }]);
    const pdf = paper?.querySelector('a[href^="/fulltext/"]');
    if (pdf) actions.set("p", ["打开全文", () => pdf.click()]);
    const bulk = boxes.some(box => box.checked);
    for (const [key, value] of [["a", "included"], ["x", "skipped"]]) {
      const button = bulk ?
        batch.querySelector('[value="' + value + '"]') :
        paper?.querySelector('form[action="/decision"] button[value="' + value + '"]');
      if (button) actions.set(key, [button.textContent + (bulk ? " · " + batch.querySelector("output").textContent :
        " #" + links[index].hash.slice(6)), () => button.click()]);
    }
    const undo = list.querySelector(".operations > div form button");
    if (undo) actions.set("z", [undo.textContent, () => undo.click()]);
    return actions;
  }

  let request;
  async function results() {
    request?.abort();
    request = new AbortController();
    const output = search.querySelector(".results");
    output.textContent = "搜索中…";
    try {
      const response = await fetch("/search?q=" + encodeURIComponent(query.value), {signal: request.signal});
      if (!response.ok) throw Error();
      const matches = await response.json();
      output.textContent = matches.length ? "课题关联 " + matches.length : "未找到文献";
      for (const match of matches) {
        const link = document.createElement("a");
        const target = new URL(match.url, location.href);
        if (origin && String(match.topic) === topic) target.searchParams.set("origin", origin);
        link.href = target.href;
        const name = reader.querySelector('.topics [data-topic="' + match.topic + '"]')?.firstChild;
        link.textContent = (name?.textContent || "课题 " + match.topic) + " · " + match.title;
        output.append(link);
      }
    } catch (error) {
      if (error.name !== "AbortError") output.textContent = "搜索失败，请重新输入或重试。";
    }
  }
  query.addEventListener("input", results);
  query.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing && event.keyCode !== 229)
      search.querySelector(".results a")?.click();
  });
  search.addEventListener("click", event => {
    if (event.target.closest(".results a")) search.close();
  });
  const opener = document.querySelector("#search");
  opener.hidden = false;
  opener.onclick = () => {
    const menu = search.querySelector(".commands");
    menu.replaceChildren();
    for (const [key, [label, run]] of commands()) {
      const button = document.createElement("button");
      button.textContent = label + " " + (key === " " ? "空格" : key.toUpperCase());
      button.onclick = () => { search.close(); run(); };
      menu.append(button);
    }
    search.showModal();
    query.select();
    results();
  };
  for (const dialog of [preview, search]) dialog.querySelector("button").onclick = () => dialog.close();
  detail.querySelector(".controls").hidden = !papers.length;
  for (const button of detail.querySelectorAll("[data-key]")) {
    button.onclick = () => commands().get(button.dataset.key)?.[1]();
  }

  document.addEventListener("keydown", event => {
    if (event.defaultPrevented || event.repeat || event.isComposing || event.keyCode === 229 ||
        event.altKey || event.shiftKey || document.querySelector("dialog[open]") ||
        event.target.isContentEditable || event.target.closest("input,textarea,select,button,form,summary")) return;
    const key = event.key.toLowerCase();
    if (event.ctrlKey || event.metaKey) {
      if (key !== "k") return;
      event.preventDefault();
      opener.click();
      return;
    }
    if (!["j", "k", " ", "a", "x", "z", "p"].includes(key)) return;
    const action = commands().get(key);
    if (!action) return;
    event.preventDefault();
    action[1]();
  });
})();
