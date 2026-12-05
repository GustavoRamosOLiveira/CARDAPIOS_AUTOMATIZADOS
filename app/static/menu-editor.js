(() => {
  const token = document.querySelector('input[name="csrf_token"]')?.value;
  const categoryList = document.getElementById("categorias");

  async function persist(url, items) {
    const ids = [...items.querySelectorAll(":scope > [data-sort-id]")].map((item) => Number(item.dataset.sortId));
    try {
      const response = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": token },
        body: JSON.stringify({ ids }),
      });
      if (!response.ok) throw new Error("Não foi possível salvar a ordem.");
    } catch (error) {
      window.alert(error.message || "Não foi possível salvar a ordem.");
      window.location.reload();
    }
  }

  function configureList(list, url) {
    let dragged = null;
    list.addEventListener("click", (event) => {
      const button = event.target.closest("[data-move]");
      if (!button) return;
      const item = button.closest("[data-sort-id]");
      let sibling = button.dataset.move === "up" ? item.previousElementSibling : item.nextElementSibling;
      while (sibling && !sibling.matches("[data-sort-id]")) {
        sibling = button.dataset.move === "up" ? sibling.previousElementSibling : sibling.nextElementSibling;
      }
      if (!sibling) return;
      if (button.dataset.move === "up") item.before(sibling);
      else item.after(sibling);
      persist(url, list);
    });
    list.addEventListener("dragstart", (event) => {
      const item = event.target.closest("[data-sort-id][draggable='true']");
      if (!item) return;
      dragged = item;
      item.classList.add("is-dragging");
      event.dataTransfer.effectAllowed = "move";
    });
    list.addEventListener("dragend", () => {
      dragged?.classList.remove("is-dragging");
      dragged = null;
    });
    list.addEventListener("dragover", (event) => {
      if (!dragged) return;
      event.preventDefault();
      const target = event.target.closest("[data-sort-id][draggable='true']");
      if (!target || target === dragged) return;
      const after = event.clientY > target.getBoundingClientRect().top + target.offsetHeight / 2;
      target.parentElement.insertBefore(dragged, after ? target.nextSibling : target);
    });
    list.addEventListener("drop", (event) => {
      if (!dragged) return;
      event.preventDefault();
      persist(url, list);
    });
  }

  if (categoryList) {
    configureList(categoryList, "/painel/categorias/ordenar");
  }
  document.querySelectorAll("[data-product-category]").forEach((group) => {
    const list = group.querySelector(".product-order-list");
    if (list) configureList(list, `/painel/categorias/${group.dataset.productCategory}/ordenar-produtos`);
  });
  const search = document.getElementById("product-order-search");
  if (search) search.addEventListener("input", () => {
    const term = search.value.trim().toLocaleLowerCase("pt-BR");
    document.querySelectorAll(".product-order-group").forEach((group) => {
      let visible = 0;
      group.querySelectorAll(".product-order-item").forEach((item) => {
        const matches = item.textContent.toLocaleLowerCase("pt-BR").includes(term);
        item.hidden = !matches;
        if (matches) visible += 1;
      });
      group.hidden = visible === 0;
    });
  });
})();
