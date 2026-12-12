
(() => {
  const config = window.menuConfig;
  const cart = [];
  const trackedProducts = new Set();
  const analyticsTimers = new Map();

  function trackEvent(eventType, extra = {}) {
    fetch(`/api/restaurantes/${encodeURIComponent(config.restaurantSlug)}/analytics`, {
      method: "POST",
      keepalive: true,
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": config.csrfToken,
      },
      body: JSON.stringify({
        event_type: eventType,
        event_id: crypto.randomUUID(),
        ...extra,
      }),
    }).catch(() => {});
  }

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

  const formatMoney = (cents) =>
    (cents / 100).toLocaleString("pt-BR", {
      style: "currency",
      currency: "BRL",
    });

  // Localiza o card correspondente sem montar seletores CSS dinâmicos.
  const cardFor = (item) => {
    const buttons = document.querySelectorAll(".add-product");

    const button = [...buttons].find((element) => {
      if (item.combo_id !== undefined && item.combo_id !== null) {
        return Number(element.dataset.comboId) === Number(item.combo_id);
      }

      return Number(element.dataset.productId) === Number(item.product_id);
    });

    return button?.closest(".product-card") || null;
  };

  function invalidateQuote() {
    quoteRequestId += 1;
    latestQuote = null;
  }

  document.querySelectorAll(".add-product").forEach((button) => {
    button.addEventListener("click", () => {
      const card = button.closest(".product-card");

      if (!card) {
        const errorBox = document.getElementById("checkout-error");
        errorBox.className = "notice error";
        errorBox.textContent = "Não foi possível localizar os dados deste produto. Atualize a página e tente novamente.";
        errorBox.hidden = false;
        dialog.showModal();
        return;
      }

      const invalidGroup = [...card.querySelectorAll(".addon-group")].find((group) => {
        const selected = group.querySelectorAll(".addon-choice:checked").length;
        return selected < Number(group.dataset.min) || selected > Number(group.dataset.max);
      });

      if (invalidGroup) {
        const errorBox = document.getElementById("checkout-error");
        errorBox.className = "notice info";
        errorBox.textContent = `Revise as escolhas em ${invalidGroup.querySelector("legend")?.textContent || "adicionais"}.`;
        errorBox.hidden = false;
        dialog.showModal();
        return;
      }

      const addonIds = [...card.querySelectorAll(".addon-choice:checked")]
        .map((input) => Number(input.value));

      const noteInput = card.querySelector(".product-note-input");
      const note = noteInput?.value.trim() || "";

      const comboId = button.dataset.comboId
        ? Number(button.dataset.comboId)
        : null;

      const productId = button.dataset.productId
        ? Number(button.dataset.productId)
        : null;

      if (!comboId && !productId) {
        const errorBox = document.getElementById("checkout-error");
        errorBox.className = "notice error";
        errorBox.textContent = "Não foi possível identificar este produto.";
        errorBox.hidden = false;
        dialog.showModal();
        return;
      }

      if (productId) {
        trackEvent("cart_add", { product_id: productId });
      }

      const key = `${comboId || productId}:${[...addonIds].sort((a, b) => a - b).join(",")}:${note}`;
      const existing = cart.find((item) => item.key === key);

      if (existing) {
        existing.quantity = Math.min(99, existing.quantity + 1);
      } else {
        cart.push({
          key,
          ...(comboId ? { combo_id: comboId } : { product_id: productId }),
          quantity: 1,
          addon_ids: addonIds,
          note,
        });
      }

      card.querySelectorAll(".addon-choice").forEach((input) => {
        input.checked = false;
      });

      if (noteInput) {
        noteInput.value = "";
      }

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

      const quoted = latestQuote?.items?.[index] || null;

      const row = document.createElement("div");
      row.className = "cart-row";

      const name = document.createElement("strong");

      const productCard = cardFor(item);
      const productTitle = productCard
        ?.querySelector("h3")
        ?.textContent
        ?.trim();

      name.textContent =
        quoted?.product ||
        productTitle ||
        (item.combo_id
          ? `Combo #${item.combo_id}`
          : `Produto #${item.product_id}`);

      const detail = document.createElement("p");
      detail.className = "cart-row-detail";

      const detailParts = [];

      if (quoted?.addons?.length) {
        detailParts.push(`Adicionais: ${quoted.addons.join(", ")}`);
      }

      if (quoted?.combo_components?.length) {
        detailParts.push(
          `Inclui: ${quoted.combo_components
            .map((part) => `${part.quantity} × ${part.name}`)
            .join(", ")}`
        );
      }

      if (quoted?.promotion_name) {
        detailParts.push(`Promoção: ${quoted.promotion_name}`);
      }

      if (item.note) {
        detailParts.push(`Obs.: ${item.note}`);
      }

      detail.textContent =
        detailParts.join(" · ") ||
        (quoted ? "" : "Calculando valores do item...");

      const quantity = document.createElement("span");
      quantity.textContent = `Quantidade: ${item.quantity}`;

      const lineValue = document.createElement("strong");
      lineValue.className = "cart-line-price";
      lineValue.textContent = quoted
        ? formatMoney(quoted.unit_price_cents * item.quantity)
        : "";

      const controls = document.createElement("div");
      controls.className = "cart-row-controls";

      const less = document.createElement("button");
      less.type = "button";
      less.className = "button secondary small";
      less.textContent = "−";
      less.setAttribute(
        "aria-label",
        `Remover uma unidade de ${name.textContent}`
      );

      less.addEventListener("click", () => {
        item.quantity -= 1;

        if (item.quantity <= 0) {
          cart.splice(index, 1);
        }

        invalidateQuote();
        renderCart();
        refreshQuote();
      });

      const more = document.createElement("button");
      more.type = "button";
      more.className = "button secondary small";
      more.textContent = "+";
      more.setAttribute(
        "aria-label",
        `Adicionar uma unidade de ${name.textContent}`
      );

      more.addEventListener("click", () => {
        item.quantity = Math.min(99, item.quantity + 1);

        invalidateQuote();
        renderCart();
        refreshQuote();
      });

      controls.append(less, more);

      const copy = document.createElement("div");
      copy.className = "cart-row-copy";
      copy.append(name);

      if (detail.textContent) {
        copy.append(detail);
      }

      row.append(copy, quantity, lineValue, controls);
      container.append(row);
    });

    document.getElementById("cart-count").textContent = count;

    const subtotalLine = document.getElementById("cart-subtotal-line");

    if (subtotalLine) {
      subtotalLine.textContent = latestQuote
        ? formatMoney(latestQuote.subtotal_cents)
        : cart.length
          ? "Calculando..."
          : formatMoney(0);
    }

    const promotionLine = document.getElementById("cart-promotion-line");

    if (promotionLine) {
      const savings =
        latestQuote?.items?.reduce(
          (sum, line) =>
            sum +
            Math.max(
              0,
              line.base_unit_price_cents - line.unit_price_cents
            ) *
              line.quantity,
          0
        ) || 0;

      promotionLine.hidden = savings <= 0;

      const promotionValue = promotionLine.querySelector("dd");

      if (promotionValue) {
        promotionValue.textContent =
          savings > 0
            ? `- ${formatMoney(savings)} (já aplicado)`
            : "";
      }
    }

    const discountLine = document.getElementById("cart-discount-line");

    if (discountLine) {
      discountLine.hidden = !latestQuote || !latestQuote.discount_cents;

      const discountValue = discountLine.querySelector("dd");

      if (discountValue) {
        discountValue.textContent =
          latestQuote?.discount_cents
            ? `- ${formatMoney(latestQuote.discount_cents)}${
                latestQuote.coupon_code
                  ? ` (${latestQuote.coupon_code})`
                  : ""
              }`
            : "";
      }
    }

    document.getElementById("cart-total").textContent = latestQuote
      ? formatMoney(latestQuote.total_cents)
      : cart.length
        ? "Calculando..."
        : formatMoney(0);

    document.getElementById("checkout-total").textContent = latestQuote
      ? formatMoney(latestQuote.total_cents)
      : cart.length
        ? "Calculando..."
        : formatMoney(0);

    if (deliveryFeeLine) {
      if (latestQuote) {
        deliveryFeeLine.textContent = formatMoney(
          latestQuote.delivery_fee_cents
        );
      } else if (
        config.deliveryRatesEnabled &&
        document.getElementById("fulfillment").value === "delivery"
      ) {
        deliveryFeeLine.textContent =
          deliveryCity && deliveryCity.options.length <= 1
            ? "Entrega indisponível: o restaurante ainda não cadastrou cidades."
            : "Selecione cidade e bairro para calcular a entrega.";
      } else {
        deliveryFeeLine.textContent = formatMoney(0);
      }
    }

    document.getElementById("delivery-fee-label").textContent =
      document.getElementById("fulfillment").value === "pickup"
        ? "Retirada"
        : "Taxa de entrega";

    document.getElementById("cart-empty").hidden = cart.length > 0;

    document.getElementById("submit-order").disabled =
      cart.length === 0 ||
      !latestQuote ||
      (config.deliveryRatesEnabled &&
        document.getElementById("fulfillment").value === "delivery" &&
        !latestQuote);

    document.getElementById("refresh-quote").disabled = cart.length === 0;
  }

  async function refreshQuote() {
    const requestId = ++quoteRequestId;

    latestQuote = null;
    renderCart();

    if (!cart.length) {
      return false;
    }

    const errorBox = document.getElementById("checkout-error");
    const fulfillment = document.getElementById("fulfillment").value;

    if (
      config.deliveryRatesEnabled &&
      fulfillment === "delivery" &&
      (!deliveryCity.value || !deliveryNeighborhood.value)
    ) {
      errorBox.className = "notice info";
      errorBox.textContent =
        deliveryCity.options.length <= 1
          ? "Entrega indisponível: o restaurante ainda não cadastrou cidades."
          : "Selecione uma cidade e um bairro para calcular a taxa.";
      errorBox.hidden = false;

      return false;
    }

    const formData = new FormData(
      document.getElementById("checkout-form")
    );

    const payload = Object.fromEntries(formData.entries());

    payload.items = cart.map(
      ({ product_id, combo_id, quantity, addon_ids, note }) => ({
        product_id,
        combo_id,
        quantity,
        addon_ids,
        note,
      })
    );

    try {
      const response = await fetch(
        `/api/restaurantes/${encodeURIComponent(config.restaurantSlug)}/cotacao`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": config.csrfToken,
          },
          body: JSON.stringify(payload),
        }
      );

      const result = await response.json();

      if (!response.ok) {
        throw new Error(
          result.error || "Não foi possível calcular o total."
        );
      }

      if (requestId !== quoteRequestId) {
        return false;
      }

      latestQuote = result;
      renderCart();
      errorBox.hidden = true;

      return true;
    } catch (error) {
      if (requestId !== quoteRequestId) {
        return false;
      }

      errorBox.className = "notice error";
      errorBox.textContent =
        error.message || "Falha ao calcular o total.";
      errorBox.hidden = false;

      return false;
    }
  }

  function estimateSubtotal() {
    return cart.reduce((sum, item) => {
      const product = cardFor(item);

      if (!product) {
        return sum;
      }

      const priceElement = product.querySelector(".price");

      if (!priceElement) {
        return sum;
      }

      const priceText = priceElement.textContent
        .replace(/[^\d,]/g, "")
        .replace(",", ".");

      const price = Math.round(Number(priceText) * 100);

      if (!Number.isFinite(price)) {
        return sum;
      }

      const addonPrices = item.addon_ids.reduce(
        (total, addonId) => {
          const addon = [...product.querySelectorAll(".addon-choice")]
            .find((element) => Number(element.value) === Number(addonId));

          if (!addon) {
            return total;
          }

          const label = addon.parentElement?.textContent || "";
          const match = label.match(/R\$\s*([\d.,]+)/);

          if (!match) {
            return total;
          }

          const addonPrice = Math.round(
            Number(
              match[1]
                .replace(/\./g, "")
                .replace(",", ".")
            ) * 100
          );

          return total +
            (Number.isFinite(addonPrice) ? addonPrice : 0);
        },
        0
      );

      return sum + (price + addonPrices) * item.quantity;
    }, 0);
  }

  async function loadNeighborhoods() {
    invalidateQuote();

    deliveryNeighborhood.replaceChildren(
      new Option("Selecione primeiro a cidade", "")
    );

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
        `/api/restaurantes/${encodeURIComponent(config.restaurantSlug)}/cidades/${encodeURIComponent(selectedCityId)}/bairros`
      );

      const result = await response.json();

      if (!response.ok) {
        throw new Error(
          result.error || "Não foi possível carregar os bairros."
        );
      }

      if (selectedCityId !== deliveryCity.value) {
        return;
      }

      deliveryNeighborhood.replaceChildren(
        new Option("Selecione um bairro", "")
      );

      result.neighborhoods.forEach((neighborhood) => {
        deliveryNeighborhood.add(
          new Option(neighborhood.name, neighborhood.id)
        );
      });

      deliveryNeighborhood.disabled = false;

      if (!result.neighborhoods.length) {
        errorBox.className = "notice info";
        errorBox.textContent =
          "Nenhum bairro foi cadastrado para esta cidade.";
        errorBox.hidden = false;
      } else {
        errorBox.hidden = true;
      }
    } catch (error) {
      errorBox.className = "notice error";
      errorBox.textContent =
        error.message || "Falha ao carregar os bairros.";
      errorBox.hidden = false;
    }
  }

  document.getElementById("open-cart").addEventListener("click", () => {
    if (cart.length) {
      trackEvent("quote_started");
    }

    dialog.showModal();
  });

  document.querySelectorAll("[data-analytics-category-id]").forEach((link) => {
    link.addEventListener("click", () =>
      trackEvent("category_view", {
        category_id: Number(link.dataset.analyticsCategoryId),
      })
    );
  });

  if ("IntersectionObserver" in window) {
    const observer = new IntersectionObserver(
      (entries) =>
        entries.forEach((entry) => {
          const card = entry.target;
          const productId = Number(card.dataset.analyticsProductId);

          if (!entry.isIntersecting || trackedProducts.has(productId)) {
            clearTimeout(analyticsTimers.get(productId));
            analyticsTimers.delete(productId);
            return;
          }

          if (!analyticsTimers.has(productId)) {
            analyticsTimers.set(
              productId,
              setTimeout(() => {
                trackedProducts.add(productId);
                analyticsTimers.delete(productId);
                trackEvent("product_view", {
                  product_id: productId,
                });
              }, 1000)
            );
          }
        }),
      { threshold: 0.6 }
    );

    document
      .querySelectorAll("[data-analytics-product-id]")
      .forEach((card) => observer.observe(card));
  }

  document
    .getElementById("refresh-quote")
    .addEventListener("click", refreshQuote);

  document.getElementById("fulfillment").addEventListener("change", (event) => {
    const isDelivery = event.target.value === "delivery";

    document.getElementById("address-fields").hidden = !isDelivery;
    document.querySelector('[name="street"]').required = isDelivery;
    document.querySelector('[name="number"]').required = isDelivery;

    if (deliveryLocationFields) {
      deliveryLocationFields.hidden = !isDelivery;
    }

    if (deliveryCity) {
      deliveryCity.required = isDelivery;
    }

    if (deliveryNeighborhood) {
      deliveryNeighborhood.required = isDelivery;
    }

    invalidateQuote();
    renderCart();
    refreshQuote();
  });

  if (deliveryCity) {
    deliveryCity.addEventListener("change", loadNeighborhoods);
  }

  if (deliveryNeighborhood) {
    deliveryNeighborhood.addEventListener("change", () => {
      invalidateQuote();
      renderCart();
      refreshQuote();
    });
  }

  const coupon = document.querySelector('[name="coupon_code"]');

  if (coupon) {
    coupon.addEventListener("change", () => {
      invalidateQuote();
      renderCart();
      refreshQuote();
    });
  }

  const applyCoupon = document.getElementById("apply-coupon");

  if (applyCoupon) {
    applyCoupon.addEventListener("click", () => {
      invalidateQuote();
      renderCart();
      refreshQuote();
    });
  }

  const removeCoupon = document.getElementById("remove-coupon");

  if (removeCoupon) {
    removeCoupon.addEventListener("click", () => {
      coupon.value = "";
      invalidateQuote();
      renderCart();
      refreshQuote();
    });
  }

  document.getElementById("product-search").addEventListener("input", (event) => {
    const query = event.target.value.trim().toLocaleLowerCase("pt-BR");

    document.querySelectorAll(".product-card").forEach((card) => {
      card.hidden = !card.dataset.search.includes(query);
    });
  });

  document
    .getElementById("checkout-form")
    .addEventListener("submit", async (event) => {
      event.preventDefault();

      if (isSubmittingOrder || orderWasRegistered) {
        return;
      }

      if (!latestQuote && !(await refreshQuote())) {
        return;
      }

      isSubmittingOrder = true;

      const form = event.currentTarget;
      const submit = document.getElementById("submit-order");
      const errorBox = document.getElementById("checkout-error");
      const whatsappLink = document.getElementById("checkout-whatsapp-link");

      submit.disabled = true;
      submit.textContent = "Registrando pedido...";

      errorBox.hidden = true;
      whatsappLink.hidden = true;

      let whatsappWindow = null;
      let timeoutId = null;

      try {
        try {
          whatsappWindow = window.open("about:blank", "_blank");

          if (whatsappWindow) {
            whatsappWindow.opener = null;
          }
        } catch (_error) {
          // O link manual continuará disponível após o registro.
        }

        const formData = new FormData(form);
        const payload = Object.fromEntries(formData.entries());

        payload.idempotency_key = idempotencyKey;

        payload.items = cart.map(
          ({ product_id, combo_id, quantity, addon_ids, note }) => ({
            product_id,
            combo_id,
            quantity,
            addon_ids,
            note,
          })
        );

        const controller = new AbortController();

        timeoutId = window.setTimeout(
          () => controller.abort(),
          orderRequestTimeoutMs
        );

        const response = await fetch(
          `/api/restaurantes/${encodeURIComponent(config.restaurantSlug)}/pedidos`,
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-CSRFToken": config.csrfToken,
            },
            body: JSON.stringify(payload),
            signal: controller.signal,
          }
        );

        if (!response || typeof response.json !== "function") {
          throw new Error(
            "O servidor enviou uma resposta inesperada. Não foi possível confirmar o pedido."
          );
        }

        let result;

        try {
          result = await response.json();
        } catch (_error) {
          throw new Error(
            "O servidor enviou uma resposta inválida. Não foi possível confirmar o pedido."
          );
        }

        if (!response.ok) {
          throw new Error(
            (result && result.error) || "Falha ao registrar o pedido."
          );
        }

        if (
          !result ||
          !Number.isSafeInteger(result.order_id) ||
          result.order_id < 1 ||
          typeof result.whatsapp_url !== "string" ||
          !result.whatsapp_url.startsWith("https://wa.me/")
        ) {
          throw new Error(
            "O servidor respondeu em formato inesperado. Não foi possível confirmar o pedido."
          );
        }

        orderWasRegistered = true;

        whatsappLink.href = result.whatsapp_url;
        whatsappLink.hidden = false;

        errorBox.className = "notice success";
        errorBox.textContent =
          `Pedido #${result.order_id} registrado e aguardando confirmação do restaurante. ` +
          "A mensagem está pronta no WhatsApp; confira e toque em Enviar por lá.";

        submit.textContent = "Pedido registrado";

        if (whatsappWindow && !whatsappWindow.closed) {
          try {
            whatsappWindow.location.replace(result.whatsapp_url);
          } catch (_error) {
            whatsappWindow.close();
          }
        }
      } catch (error) {
        if (whatsappWindow && !whatsappWindow.closed) {
          whatsappWindow.close();
        }

        errorBox.className = "notice error";

        errorBox.textContent =
          error.name === "AbortError"
            ? "O servidor demorou para responder. O pedido pode ter sido recebido; tente novamente nesta página para evitar duplicidade."
            : error.message || "Falha ao enviar o pedido.";

        errorBox.hidden = false;
      } finally {
        if (timeoutId !== null) {
          window.clearTimeout(timeoutId);
        }

        isSubmittingOrder = false;

        if (!orderWasRegistered) {
          submit.disabled = cart.length === 0 || !latestQuote;
          submit.textContent = "Finalizar pelo WhatsApp";
        }
      }
    });

  document.getElementById("address-fields").hidden =
    document.getElementById("fulfillment").value !== "delivery";

  document.querySelector('[name="street"]').required =
    document.getElementById("fulfillment").value === "delivery";

  document.querySelector('[name="number"]').required =
    document.getElementById("fulfillment").value === "delivery";

  renderCart();
})();
