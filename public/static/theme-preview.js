(() => {
  const preview = document.getElementById("theme-preview");
  const form = document.querySelector("[data-theme-form]");
  const presets = window.themePresets;
  if (!preview || !form || !presets) return;

  const colors = ["primary", "secondary", "background", "text", "button", "highlight", "card"];
  const fields = Object.fromEntries(colors.map((name) => [name, form.elements.namedItem(name)]));
  const selectedPreset = () => form.querySelector('[name="preset"]:checked')?.value || "modern-light";
  const selectedMode = () => form.elements.namedItem("mode")?.value || "light";

  function themeForPreview() {
    const preset = selectedPreset();
    const mode = selectedMode();
    const theme = { ...presets[preset], preset, mode };
    if (mode === "dark") {
      Object.assign(theme, {
        background: "#121917",
        text: "#F1F5F2",
        secondary: "#B5C2BA",
        card: "#202A25"
      });
    }
    return theme;
  }

  function render(theme, usePresetColors = false) {
    if (usePresetColors) {
      colors.forEach((name) => {
        if (fields[name]) fields[name].value = theme[name];
      });
    } else {
      colors.forEach((name) => {
        if (fields[name]) theme[name] = fields[name].value;
      });
    }
    preview.dataset.preset = theme.preset;
    preview.dataset.mode = theme.mode;
    preview.dataset.cardStyle = form.elements.namedItem("card_style")?.value || theme.card_style;
    colors.forEach((name) => preview.style.setProperty(`--menu-${name}`, theme[name]));

    const description = form.elements.namedItem("menu_text");
    if (description) {
      document.getElementById("preview-description").textContent =
        description.value || document.getElementById("preview-description").dataset.fallback || "";
    }
    const logoField = form.elements.namedItem("logo_url");
    const logo = document.getElementById("preview-logo");
    const monogram = preview.querySelector(".preview-monogram");
    if (logoField && logo) {
      logo.src = logoField.value;
      logo.hidden = !logoField.value;
      if (monogram) monogram.hidden = Boolean(logoField.value);
    }
  }

  form.querySelectorAll('[name="preset"]').forEach((input) => {
    input.addEventListener("change", () => render(themeForPreview(), true));
  });
  form.elements.namedItem("mode")?.addEventListener("change", () => render(themeForPreview(), true));
  colors.forEach((name) => fields[name]?.addEventListener("input", () => render(themeForPreview())));
  form.elements.namedItem("menu_text")?.addEventListener("input", () => render(themeForPreview()));
  form.elements.namedItem("logo_url")?.addEventListener("input", () => render(themeForPreview()));
  form.elements.namedItem("card_style")?.addEventListener("change", () => render(themeForPreview()));

  render(themeForPreview());
})();
