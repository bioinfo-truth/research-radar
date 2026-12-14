(() => {
  const panel = document.querySelector("#assistant");
  const open = document.querySelector("#ask");
  const form = panel.querySelector("form");
  const output = panel.querySelector("div");
  let pending;

  function clear() {
    pending?.abort();
    form.reset();
    output.replaceChildren();
  }

  async function load(url) {
    pending?.abort();
    const request = new AbortController();
    pending = request;
    output.textContent = "正在核对课题与证据…";
    try {
      const response = await fetch(url, {signal: request.signal, cache: "no-store"});
      if (!response.ok) throw new Error();
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      if (request.signal.aborted) return;
      output.replaceChildren(...page.querySelector("main").childNodes);
      output.focus();
    } catch {
      if (request.signal.aborted) return;
      clear();
      output.textContent = "结果不可用。请核对课题、权限和输入后重新提问。";
    }
  }

  open.hidden = false;
  open.onclick = () => { clear(); panel.showModal(); };
  panel.querySelector("button").onclick = () => panel.close();
  panel.onclose = clear;
  window.addEventListener("pagehide", () => { panel.close(); clear(); });
  form.oninput = () => { pending?.abort(); output.replaceChildren(); };
  form.onsubmit = event => {
    event.preventDefault();
    load("/assistant?" + new URLSearchParams(new FormData(form)));
  };
  output.onclick = event => {
    const link = event.target.closest("a");
    if (!link) return;
    event.preventDefault();
    load(link.href);
  };
})();
