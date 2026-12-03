(() => {
  const config = window.menuConfig;
  const cart = [];
  let idempotencyKey = crypto.randomUUID();
  let isSubmittingOrder = false;
  let orderWasRegistered = false;
  const orderRequestTimeoutMs = 30000;
  const dialog = document.getElementById("cart-dialog");
  const deliveryCity = document.getElementById("delivery-city");
  const deliveryNeighborhood = document.getElementById("delivery-neighborhood");
  const deliveryLocationFields = document.getElementById("delivery-location-fields");
  const deliveryFeeLine = document.getElementById("delivery-fee-line");
  let latestQuote = null;
  let quoteRequestId = 0;
  const formatMoney = (cents) => (cents / 100).toLocaleString("pt-BR", { style: "currency", currency: "BRL" });

  function invalidateQuote() {
    quoteRequestId += 1;
    latestQuote = null;
  }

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
      invalidateQuote();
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
        invalidateQuote();
        renderCart();
        refreshQuote();
      });
      const more = document.createElement("button");
      more.type = "button";
      more.className = "button secondary small";
      more.textContent = "+";
      more.addEventListener("click", () => {
        item.quantity = Math.min(99, item.quantity + 1);
        invalidateQuote();
        renderCart();
        refreshQuote();
      });
      controls.append(less, more);
      row.append(name, quantity, controls);
      container.append(row);
    });
    document.getElementById("cart-count").textContent = count;
    const total = latestQuote ? latestQuote.total_cents : estimateSubtotal();
    document.getElementById("cart-total").textContent = formatMoney(total);
    document.getElementById("checkout-total").textContent = formatMoney(total);
    if (deliveryFeeLine) {
      if (latestQuote) {
        deliveryFeeLine.textContent = `Taxa de entrega: ${formatMoney(latestQuote.delivery_fee_cents)}`;
      } else if (config.deliveryRatesEnabled && document.getElementById("fulfillment").value === "delivery") {
        deliveryFeeLine.textContent = deliveryCity && deliveryCity.options.length <= 1
          ? "Entrega indisponível: o restaurante ainda não cadastrou cidades."
          : "Selecione cidade e bairro para calcular a entrega.";
      } else {
        deliveryFeeLine.textContent = "Entrega: R$ 0,00";
      }
    }
    document.getElementById("cart-empty").hidden = cart.length > 0;
    document.getElementById("submit-order").disabled = cart.length === 0
      || (config.deliveryRatesEnabled
        && document.getElementById("fulfillment").value === "delivery"
        && !latestQuote);
    document.getElementById("refresh-quote").disabled = cart.length === 0;
  }

  async function refreshQuote() {
    const requestId = ++quoteRequestId;
    latestQuote = null;
    renderCart();
    if (!cart.length) return false;
    const errorBox = document.getElementById("checkout-error");
    const fulfillment = document.getElementById("fulfillment").value;
    if (config.deliveryRatesEnabled && fulfillment === "delivery"
        && (!deliveryCity.value || !deliveryNeighborhood.value)) {
      errorBox.className = "notice info";
      errorBox.textContent = deliveryCity.options.length <= 1
        ? "Entrega indisponível: o restaurante ainda não cadastrou cidades."
        : "Selecione uma cidade e um bairro para calcular a taxa.";
      errorBox.hidden = false;
      return false;
    }
    const formData = new FormData(document.getElementById("checkout-form"));
    const payload = Object.fromEntries(formData.entries());
    payload.items = cart.map(({ product_id, quantity, addon_ids, note }) => ({ product_id, quantity, addon_ids, note }));
    try {
      const response = await fetch(`/api/restaurantes/${encodeURIComponent(config.restaurantSlug)}/cotacao`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": config.csrfToken },
        body: JSON.stringify(payload)
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Não foi possível calcular o total.");
      if (requestId !== quoteRequestId) return false;
      latestQuote = result;
      renderCart();
      errorBox.hidden = true;
      return true;
    } catch (error) {
      if (requestId !== quoteRequestId) return false;
      errorBox.className = "notice error";
      errorBox.textContent = error.message || "Falha ao calcular o total.";
      errorBox.hidden = false;
      return false;
    }
  }

  function estimateSubtotal() {
    return cart.reduce((sum, item) => {
      const product = document.querySelector(`[data-product-id="${item.product_id}"]`).closest(".product-card");
      const price = Math.round(Number(product.querySelector(".price").textContent.replace(/[^\d,]/g, "").replace(",", ".")) * 100);
      const addonPrices = item.addon_ids.reduce((total, addonId) => {
        const label = product.querySelector(`.addon-choice[value="${addonId}"]`).parentElement.textContent;
        const match = label.match(/R\$\s*([\d.,]+)/);
        return total + (match ? Math.round(Number(match[1].replace(".", "").replace(",", ".")) * 100) : 0);
      }, 0);
      return sum + (price + addonPrices) * item.quantity;
    }, 0);
  }

  async function loadNeighborhoods() {
    invalidateQuote();
    deliveryNeighborhood.replaceChildren(new Option("Selecione primeiro a cidade", ""));
    deliveryNeighborhood.disabled = true;
    renderCart();
    if (!deliveryCity.value) {
      refreshQuote();
      return;
    }
    const selectedCityId = deliveryCity.value;
    const errorBox = document.getElementById("checkout-error");
    try {
      const response = await fetch(
        `/api/restaurantes/${encodeURIComponent(config.restaurantSlug)}/cidades/${encodeURIComponent(selectedCityId)}/bairros`,
      );
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Não foi possível carregar os bairros.");
      if (selectedCityId !== deliveryCity.value) return;
      deliveryNeighborhood.replaceChildren(new Option("Selecione um bairro", ""));
      result.neighborhoods.forEach((neighborhood) => {
        deliveryNeighborhood.add(new Option(neighborhood.name, neighborhood.id));
      });
      deliveryNeighborhood.disabled = false;
      if (!result.neighborhoods.length) {
        errorBox.className = "notice info";
        errorBox.textContent = "Nenhum bairro foi cadastrado para esta cidade.";
        errorBox.hidden = false;
      } else {
        errorBox.hidden = true;
      }
    } catch (error) {
      errorBox.className = "notice error";
      errorBox.textContent = error.message || "Falha ao carregar os bairros.";
      errorBox.hidden = false;
    }
  }

  document.getElementById("open-cart").addEventListener("click", () => dialog.showModal());
  document.getElementById("refresh-quote").addEventListener("click", refreshQuote);
  document.getElementById("fulfillment").addEventListener("change", (event) => {
    const isDelivery = event.target.value === "delivery";
    document.getElementById("address-field").hidden = !isDelivery;
    document.querySelector('[name="address"]').required = isDelivery;
    if (deliveryLocationFields) deliveryLocationFields.hidden = !isDelivery;
    if (deliveryCity) deliveryCity.required = isDelivery;
    if (deliveryNeighborhood) deliveryNeighborhood.required = isDelivery;
    invalidateQuote();
    renderCart();
    refreshQuote();
  });
  if (deliveryCity) deliveryCity.addEventListener("change", loadNeighborhoods);
  if (deliveryNeighborhood) {
    deliveryNeighborhood.addEventListener("change", () => {
      invalidateQuote();
      renderCart();
      refreshQuote();
    });
  }
  const coupon = document.querySelector('[name="coupon_code"]');
  if (coupon) coupon.addEventListener("change", () => {
    invalidateQuote();
    renderCart();
    refreshQuote();
  });
  document.getElementById("product-search").addEventListener("input", (event) => {
    const query = event.target.value.trim().toLocaleLowerCase("pt-BR");
    document.querySelectorAll(".product-card").forEach((card) => {
      card.hidden = !card.dataset.search.includes(query);
    });
  });
  document.getElementById("checkout-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (isSubmittingOrder || orderWasRegistered) return;
    if (config.deliveryRatesEnabled && document.getElementById("fulfillment").value === "delivery"
        && !latestQuote && !await refreshQuote()) return;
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
      errorBox.textContent = `Pedido #${result.order_id} registrado. Se o WhatsApp n\u00e3o abrir automaticamente, toque no bot\u00e3o abaixo.`;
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
  document.getElementById("address-field").hidden = document.getElementById("fulfillment").value !== "delivery";
  document.querySelector('[name="address"]').required = document.getElementById("fulfillment").value === "delivery";
  renderCart();
})();
