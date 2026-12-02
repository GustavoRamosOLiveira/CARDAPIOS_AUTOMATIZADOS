(() => {
  const root = document.documentElement;
  const buttons = document.querySelectorAll("[data-theme-toggle]");

  function applyTheme(theme) {
    root.dataset.appTheme = theme;
    buttons.forEach((button) => {
      const dark = theme === "dark";
      button.setAttribute("aria-pressed", String(dark));
      button.setAttribute("aria-label", dark ? "Ativar modo claro" : "Ativar modo escuro");
      button.setAttribute("title", dark ? "Ativar modo claro" : "Ativar modo escuro");
    });
  }

  buttons.forEach((button) => {
    button.addEventListener("click", () => {
      const theme = root.dataset.appTheme === "dark" ? "light" : "dark";
      applyTheme(theme);
      try {
        localStorage.setItem("cardapios-app-theme", theme);
      } catch (error) {
        console.warn("Não foi possível salvar a preferência de tema.", error);
      }
    });
  });

  applyTheme(root.dataset.appTheme === "dark" ? "dark" : "light");
})();
