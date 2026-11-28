(() => {
  const button = document.getElementById("copy-menu-link");
  if (!button) return;
  button.addEventListener("click", async () => {
    const status = document.getElementById("copy-status");
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(button.dataset.url);
      } else {
        const field = document.createElement("textarea");
        field.value = button.dataset.url;
        field.setAttribute("readonly", "");
        field.style.position = "fixed";
        field.style.opacity = "0";
        document.body.append(field);
        field.select();
        const copied = document.execCommand("copy");
        field.remove();
        if (!copied) throw new Error("O navegador não permitiu copiar o link.");
      }
      status.textContent = "Link copiado.";
    } catch (error) {
      status.textContent = error.message || "Não foi possível copiar. Selecione e copie o endereço acima.";
    }
  });
})();
