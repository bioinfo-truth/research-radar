// Consume a selection change once so refresh and history never replay the sweep.
const url = new URL(location.href);
if (url.searchParams.has("switch")) {
  if (performance.getEntriesByType("navigation")[0]?.type === "navigate") {
    document.querySelector(".sweep")?.classList.add("active");
  }
  url.searchParams.delete("switch");
  history.replaceState(null, "", url);
}
