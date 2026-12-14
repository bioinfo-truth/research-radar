// no-store does not prevent a live document from returning via the back/forward cache.
(() => {
  const slot = document.querySelector("#trial-content");
  const retry = document.querySelector("#trial-retry");
  const status = retry.querySelector("span");
  const path = retry.querySelector("a").pathname;
  let pending;

  function show(source) {
    // A template keeps forms inert until this guard is installed. Consume it
    // once so there is no copy of the old snapshot left to restore.
    const template = source.querySelector("template#trial-snapshot");
    if (!template?.content.querySelector("main")) throw new Error("Missing trial snapshot");
    slot.replaceChildren(template.content);
    retry.hidden = true;
  }

  window.addEventListener("pagehide", () => {
    pending?.abort();
    slot.replaceChildren();
    status.textContent = "正在重新核对试用数据。";
    retry.hidden = false;
  });

  window.addEventListener("pageshow", async event => {
    if (!event.persisted) return;
    // Re-read a GET, never replay the form that produced an error page.
    const controller = new AbortController();
    pending = controller;
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch(path, {
        cache: "no-store", redirect: "error", signal: controller.signal
      });
      if (!response.ok) throw new Error("Trial unavailable");
      const html = await response.text();
      if (!controller.signal.aborted) show(new DOMParser().parseFromString(html, "text/html"));
    } catch {
      if (pending === controller) status.textContent = "页面已失效或暂时无法读取。";
    } finally {
      clearTimeout(timeout);
    }
  });

  show(document);
})();
