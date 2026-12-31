// The only persisted value is a display preference. CSS handles system mode.
(() => {
  const root = document.documentElement;
  const key = "research-radar-theme";
  const modes = ["system", "light", "dark"];
  try {
    const saved = localStorage.getItem(key);
    if (modes.includes(saved)) root.dataset.theme = saved;
  } catch {
    // Storage may be disabled for this origin.
  }

  document.addEventListener("DOMContentLoaded", () => {
    const picker = document.querySelector("#theme");
    picker.value = root.dataset.theme || "system";
    picker.parentElement.hidden = false;
    picker.addEventListener("change", () => {
      root.dataset.theme = picker.value;
      try {
        localStorage.setItem(key, picker.value);
      } catch {
        // The selection still applies to the current document.
      }
    });
  });
})();
