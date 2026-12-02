(() => {
  const config = window.menuConfig;
  const cart = [];
  let idempotencyKey = crypto.randomUUID();
  let isSubmittingOrder = false;
  let orderWasRegistered = false;
  let quoteSequence = 0;
  const orderRequestTimeoutMs = 30000;
  const dialog = document.getElementById("cart-dialog");
  const formatMoney = (cents) => (cents / 100).toLocaleString("pt-BR", { style: "currency", currency: "BRL" });

  document.querySelectorAll(".add-product").forEach((button) => {
    button.addEventListener("click", () => {
      const card = button.closest(".product-card");
      const addonIds = [...card.querySelectorAll(".addon-choice:checked")].map((input) => Number(input.value));
      const note = card.querySelector(".product-note-input").value.trim();
      const key = `${button.dataset.productId}:${addonIds.sort((a, b) => a - b).join(",")}:${note}`;
      const existing = cart.find((item) => item.key === key);
      if (existing) existing.quantity += 1;
      else cart.push({ key, product_id: Number(button.dataset.productId), quantity: 1, addon_ids: addonIds, note });
      card.querySelectorAll(".addon-choice").forEach((input) => { input.checked = false; });
      card.querySelector(".product-note-input").value = "";
      renderCart();
      refreshQuote();
    });
  });

  function renderCart() {
    const container = document.getElementById("cart-items");
    container.replaceChildren();
    let count = 0;
    cart.forEach((item, index) => {
      count += item.quantity;
      const row = document.createElement("div");
      row.className = "cart-row";
      const name = document.createElement("strong");
      name.textContent = document.querySelector(`[data-product-id="${item.product_id}"]`).closest(".product-card").querySelector("h3").textContent;
      const quantity = document.createElement("span");
      quantity.textContent = `Quantidade: ${item.quantity}`;
      const controls = document.createElement("div");
      const less = document.createElement("button");
      less.type = "button";
      less.className = "button secondary small";
      less.textContent = "−";
      less.addEventListener("click", () => {
        item.quantity -= 1;
        if (item.quantity <= 0) cart.splice(index, 1);
        renderCart();
        refreshQuote();
      });
      const more = document.createElement("button");
      more.type = "button";
      more.className = "button secondary small";
      more.textContent = "+";
      more.addEventListener("click", () => { item.quantity = Math.min(99, item.quantity + 1); renderCart(); refreshQuote(); });
      controls.append(less, more);
      row.append(name, quantity, controls);
      container.append(row);
    });
    document.getElementById("cart-count").textContent = count;
    if (!cart.length) {
      quoteSequence += 1;
      document.getElementById("cart-total").textContent = formatMoney(0);
      document.getElementById("checkout-total").textContent = formatMoney(0);
    }
    document.getElementById("cart-empty").hidden = cart.length > 0;
    document.getElementById("submit-order").disabled = cart.length === 0;
    document.getElementById("refresh-quote").disabled = cart.length === 0;
  }

  async function refreshQuote() {
    if (!cart.length) return;
    const currentQuote = ++quoteSequence;
    const formData = new FormData(document.getElementById("checkout-form"));
    const payload = Object.fromEntries(formData.entries());
    payload.items = cart.map(({ product_id, quantity, addon_ids, note }) => ({ product_id, quantity, addon_ids, note }));
    const errorBox = document.getElementById("checkout-error");
    try {
      const response = await fetch(`/api/restaurantes/${encodeURIComponent(config.restaurantSlug)}/cotacao`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": config.csrfToken },
        body: JSON.stringify(payload)
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Não foi possível calcular o total.");
      if (currentQuote !== quoteSequence) return;
      const total = result.delivery_fee_pending
        ? `Parcial ${formatMoney(result.partial_total_cents)} · taxa a confirmar`
        : formatMoney(result.total_cents);
      document.getElementById("checkout-total-label").textContent = result.delivery_fee_pending
        ? "Total parcial — sem taxa de entrega"
        : "Total";
      document.getElementById("checkout-total").textContent = total;
      document.getElementById("cart-total").textContent = total;
      errorBox.hidden = true;
    } catch (error) {
      if (currentQuote !== quoteSequence) return;
      document.getElementById("checkout-total-label").textContent = "Total";
      document.getElementById("checkout-total").textContent = "—";
      document.getElementById("cart-total").textContent = "—";
      errorBox.textContent = error.message || "Falha ao calcular o total.";
      errorBox.hidden = false;
    }
  }

  document.getElementById("open-cart").addEventListener("click", () => dialog.showModal());
  document.getElementById("refresh-quote").addEventListener("click", refreshQuote);
  document.getElementById("fulfillment").addEventListener("change", (event) => {
    document.getElementById("address-field").hidden = event.target.value !== "delivery";
    document.querySelector('[name="address"]').required = event.target.value === "delivery";
    document.getElementById("delivery-location-field").hidden = event.target.value !== "delivery";
    renderCart();
    refreshQuote();
  });
  document.querySelectorAll("[name='delivery_city'], [name='delivery_state']").forEach((field) => {
    field.addEventListener("change", refreshQuote);
  });
  const coupon = document.querySelector('[name="coupon_code"]');
  if (coupon) coupon.addEventListener("change", refreshQuote);
  document.getElementById("product-search").addEventListener("input", (event) => {
    const query = event.target.value.trim().toLocaleLowerCase("pt-BR");
    document.querySelectorAll(".product-card").forEach((card) => {
      card.hidden = !card.dataset.search.includes(query);
    });
  });
  document.getElementById("checkout-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (isSubmittingOrder || orderWasRegistered) return;
    isSubmittingOrder = true;
    const form = event.currentTarget;
    const submit = document.getElementById("submit-order");
    const errorBox = document.getElementById("checkout-error");
    const whatsappLink = document.getElementById("checkout-whatsapp-link");
    submit.disabled = true;
    submit.textContent = "Registrando pedido...";
    errorBox.hidden = true;
    whatsappLink.hidden = true;
    // Open a blank tab during the submit gesture; a popup requested after
    // fetch() may be blocked because the user gesture has expired.
    let whatsappWindow = null;
    let timeoutId = null;
    try {
      try {
        whatsappWindow = window.open("about:blank", "_blank");
        if (whatsappWindow) whatsappWindow.opener = null;
      } catch (_error) {
        // Keep going; the manual link is available after the order is recorded.
      }
      const formData = new FormData(form);
      const payload = Object.fromEntries(formData.entries());
      payload.idempotency_key = idempotencyKey;
      payload.items = cart.map(({ product_id, quantity, addon_ids, note }) => ({ product_id, quantity, addon_ids, note }));
      const controller = new AbortController();
      timeoutId = window.setTimeout(() => controller.abort(), orderRequestTimeoutMs);
      const response = await fetch(`/api/restaurantes/${encodeURIComponent(config.restaurantSlug)}/pedidos`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": config.csrfToken },
        body: JSON.stringify(payload),
        signal: controller.signal
      });
      if (!response || typeof response.json !== "function") {
        throw new Error("O servidor enviou uma resposta inesperada. Não foi possível confirmar o pedido.");
      }
      let result;
      try {
        result = await response.json();
      } catch (_error) {
        throw new Error("O servidor enviou uma resposta inválida. Não foi possível confirmar o pedido.");
      }
      if (!response.ok) throw new Error((result && result.error) || "Falha ao registrar o pedido.");
      if (!result || !Number.isSafeInteger(result.order_id) || result.order_id < 1
          || typeof result.whatsapp_url !== "string" || !result.whatsapp_url.startsWith("https://wa.me/")) {
        throw new Error("O servidor respondeu em formato inesperado. Não foi possível confirmar o pedido.");
      }
      orderWasRegistered = true;
      whatsappLink.href = result.whatsapp_url;
      whatsappLink.hidden = false;
      errorBox.className = "notice success";
      errorBox.textContent = result.delivery_fee_pending
        ? `Pedido #${result.order_id} registrado com taxa de entrega pendente. O restaurante confirmará o valor no WhatsApp.`
        : `Pedido #${result.order_id} registrado. Se o WhatsApp n\u00e3o abrir automaticamente, toque no bot\u00e3o abaixo.`;
      submit.textContent = "Pedido registrado";
      if (whatsappWindow && !whatsappWindow.closed) {
        try {
          whatsappWindow.location.replace(result.whatsapp_url);
        } catch (_error) {
          whatsappWindow.close();
        }
      }
    } catch (error) {
      if (whatsappWindow && !whatsappWindow.closed) whatsappWindow.close();
      errorBox.className = "notice error";
      errorBox.textContent = error.name === "AbortError"
        ? "O servidor demorou para responder. O pedido pode ter sido recebido; tente novamente nesta página para evitar duplicidade."
        : (error.message || "Falha ao enviar o pedido.");
      errorBox.hidden = false;
    } finally {
      if (timeoutId !== null) window.clearTimeout(timeoutId);
      isSubmittingOrder = false;
      if (!orderWasRegistered) {
        submit.disabled = cart.length === 0;
        submit.textContent = "Finalizar pelo WhatsApp";
      }
    }
  });
  renderCart();
})();
