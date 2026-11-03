(() => {
  const storageKey = "supply-ui-theme";
  let savedTheme = null;
  try {
    savedTheme = localStorage.getItem(storageKey);
  } catch {
    // 浏览器禁用本地存储时仍可在本次页面打开期间切换主题。
  }
  const themes = ["light", "mint", "pink", "sky", "dark"];
  const themeNames = { light: "经典浅色", mint: "浅绿色", pink: "浅粉色", sky: "浅蓝色", dark: "深色" };
  const initialTheme = themes.includes(savedTheme) ? savedTheme : "light";

  function applyTheme(theme, save = false) {
    if (!themes.includes(theme)) theme = "light";
    document.documentElement.dataset.theme = theme;
    document.querySelectorAll("[data-theme-option]").forEach((option) => {
      option.setAttribute("aria-checked", String(option.dataset.themeOption === theme));
    });
    document.querySelectorAll("[data-theme-trigger-swatch]").forEach((swatch) => {
      swatch.style.background = "linear-gradient(135deg,var(--brand,var(--blue)) 0 50%,var(--brand-soft,var(--blue-soft)) 50%)";
      swatch.setAttribute("aria-label", `${themeNames[theme]}风格`);
    });
    document.querySelectorAll("[data-theme-select]").forEach((select) => { select.value = theme; });
    if (save) {
      try {
        localStorage.setItem(storageKey, theme);
      } catch {
        // 本地存储不可用时不阻止主题切换。
      }
    }
  }

  applyTheme(initialTheme);
  document.addEventListener("DOMContentLoaded", () => {
    applyTheme(document.documentElement.dataset.theme || initialTheme);
    document.querySelectorAll("[data-theme-select]").forEach((select) => {
      select.addEventListener("change", () => applyTheme(select.value, true));
    });
    document.querySelectorAll("[data-theme-control]").forEach((control) => {
      const trigger = control.querySelector("[data-theme-trigger]");
      const menu = control.querySelector("[data-theme-menu]");
      const setOpen = (open) => {
        control.classList.toggle("open", open);
        menu.hidden = !open;
        trigger.setAttribute("aria-expanded", String(open));
      };
      trigger.addEventListener("click", () => setOpen(menu.hidden));
      control.querySelectorAll("[data-theme-option]").forEach((option) => {
        option.addEventListener("click", () => {
          applyTheme(option.dataset.themeOption, true);
          setOpen(false);
        });
      });
      document.addEventListener("click", (event) => {
        if (!control.contains(event.target)) setOpen(false);
      });
      control.addEventListener("keydown", (event) => {
        if (event.key === "Escape") { setOpen(false); trigger.focus(); }
      });
    });
  });
})();
