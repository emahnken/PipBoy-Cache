/*
 * Field Cache
 * Copyright (c) 2026 Field Cache contributors.
 * Based on PrepperCache, Copyright (c) 2026 Aaron Morris / A2ThreeD.
 * Apply and persist the browser's portal appearance.
 */
(() => {
  const preferenceKey = "fieldcache-theme";
  const defaultTheme = "terminal-green";
  const validTheme = (theme) => ["terminal-green", "terminal-amber", "field-olive", "charcoal-blue", "light"].includes(theme);

  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    document.querySelectorAll("img[data-logo-base]").forEach((logo) => {
      logo.src = logo.dataset.logoBase + "field-cache-" + theme + ".svg";
    });

    const select = document.getElementById("portal-theme");
    if (select) select.value = theme;
  }

  // The Kiwix library index has no way back to the portal, so add one.
  function addLibraryHomeLink() {
    const nav = document.querySelector(".kiwixNav");
    if (!nav || nav.querySelector(".fieldcache-home-link")) return;
    const link = document.createElement("a");
    link.className = "fieldcache-home-link";
    link.href = "/";
    link.textContent = "← Home";
    link.setAttribute("aria-label", "Back to the Field Cache home page");
    nav.insertBefore(link, nav.querySelector(".kiwixNav__filters"));
  }

  let theme = defaultTheme;
  try {
    let saved = localStorage.getItem(preferenceKey);
    if (saved === null) {
      saved = localStorage.getItem("preppercache-theme"); // legacy key from before the Field Cache rename
      if (saved !== null) {
        localStorage.setItem(preferenceKey, saved);
        localStorage.removeItem("preppercache-theme"); // legacy key from before the Field Cache rename
      }
    }
    if (validTheme(saved)) theme = saved;
  } catch {
    // The default works when browser storage is unavailable.
  }
  applyTheme(theme);

  document.addEventListener("DOMContentLoaded", () => {
    applyTheme(document.documentElement.dataset.theme);
    addLibraryHomeLink();
    const select = document.getElementById("portal-theme");
    select?.addEventListener("change", () => {
      if (!validTheme(select.value)) return;
      applyTheme(select.value);
      try {
        localStorage.setItem(preferenceKey, select.value);
      } catch {
        // Keep the selected appearance for the current page.
      }
    });
  });

  window.addEventListener("storage", (event) => {
    if (event.key === preferenceKey) applyTheme(validTheme(event.newValue) ? event.newValue : defaultTheme);
  });
})();
