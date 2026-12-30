
(() => {
  const root = document.querySelector("[data-editor]");
  if (!root) return;

  const status = root.querySelector("[data-status]");
  const sectionsHost = root.querySelector("[data-sections]");
  const preview = root.querySelector("[data-preview]");
  const previewWrap = root.querySelector("[data-preview-wrap]");

  let config = JSON.parse(
    root.querySelector("[data-initial]").textContent
  );

  const csrf = document.querySelector(
    'meta[name="csrf-token"]'
  )?.content || "";

  const clone = value => JSON.parse(JSON.stringify(value));

  const MAX_GALLERY_IMAGES = 8;
  const MIN_INTERVAL = 2000;
  const MAX_INTERVAL = 15000;

  const sectionDefaults = {
    hero: {
      type: "hero",
      eyebrow: "",
      title: "Nova seção",
      body: "Escreva uma apresentação curta.",
      image_url: "",
      button_label: "",
      button_url: "/entrar",
      secondary_label: "",
      secondary_url: "/#planos"
    },

    features: {
      type: "features",
      eyebrow: "",
      title: "Benefícios",
      body: "",
      items: ["Um benefício para seus clientes"]
    },

    text: {
      type: "text",
      eyebrow: "",
      title: "Uma nova seção",
      body: "Conte sua história.",
      items: [],
      image_url: ""
    },

    gallery: {
      type: "gallery",
      eyebrow: "",
      title: "Galeria de imagens",
      body: "",
      image_url: "",
      images: [],
      interval: 5000
    },

    video: {
      type: "video",
      eyebrow: "",
      title: "Vídeo",
      body: "",
      video_url: ""
    },

    cta: {
      type: "cta",
      eyebrow: "",
      title: "Vamos começar?",
      body: "Conheça os planos disponíveis.",
      button_label: "Ver planos",
      button_url: "/#planos"
    }
  };

  const labels = {
    eyebrow: "Linha de apoio",
    title: "Título",
    body: "Descrição",
    image_url: "Endereço da imagem",
    video_url: "Link do YouTube ou Vimeo",
    button_label: "Texto do botão",
    button_url: "Link do botão",
    secondary_label: "Texto do segundo botão",
    secondary_url: "Link do segundo botão",
    items: "Lista (um item por linha)"
  };

  const sectionNames = {
    hero: "Capa",
    features: "Benefícios",
    gallery: "Carrossel",
    video: "Vídeo",
    cta: "Convite final",
    text: "Texto e imagem"
  };

  let previewTimers = [];

  function setStatus(message, error = false) {
    if (!status) return;

    status.textContent = message;
    status.classList.toggle("is-error", error);
  }

  function normalizeGallery(section) {
    if (!Array.isArray(section.images)) {
      section.images = [];
    }

    section.images = section.images.filter(
      image => typeof image === "string" && image.trim()
    );

    const interval = Number(section.interval);

    section.interval = Number.isFinite(interval)
      ? Math.min(
          MAX_INTERVAL,
          Math.max(MIN_INTERVAL, interval)
        )
      : 5000;
  }

  function applyThemeControls() {
    root.querySelectorAll("[data-theme]").forEach(input => {
      const key = input.dataset.theme;

      input.value = config.theme[key];

      if (input.type === "checkbox") {
        input.checked = Boolean(config.theme[key]);
      }

      const output = root.querySelector(
        `[data-output="${key}"]`
      );

      if (output) {
        output.value = `${config.theme[key]} px`;
      }
    });
  }

  async function uploadImage(file) {
    if (!file) return "";

    if (file.size > 1500000) {
      throw new Error(
        `A imagem "${file.name}" deve ter no máximo 1,5 MB.`
      );
    }

    const form = new FormData();
    form.append("image", file);

    const response = await fetch("/admin/landing/imagem", {
      method: "POST",
      headers: {
        "X-CSRFToken": csrf
      },
      body: form
    });

    let result;

    try {
      result = await response.json();
    } catch (_) {
      throw new Error(
        "O servidor retornou uma resposta inválida ao enviar a imagem."
      );
    }

    if (!response.ok) {
      throw new Error(
        result.error || "Não foi possível enviar a imagem."
      );
    }

    if (!result.image_url) {
      throw new Error(
        "O servidor não retornou o endereço da imagem."
      );
    }

    return result.image_url;
  }

  function makeField(sectionIndex, key, value) {
    const label = document.createElement("label");
    label.className = "landing-field";
    label.textContent = labels[key] || key;

    let input;

    if (key === "body" || key === "items") {
      input = document.createElement("textarea");
      input.rows = key === "body" ? 3 : 4;

      input.value = key === "items"
        ? (Array.isArray(value) ? value.join("\n") : "")
        : (value || "");
    } else {
      input = document.createElement("input");
      input.type = "text";
      input.maxLength = key === "title" ? 180 : 1500;
      input.value = value || "";
    }

    input.addEventListener("input", () => {
      config.sections[sectionIndex][key] =
        key === "items"
          ? input.value
              .split("\n")
              .map(item => item.trim())
              .filter(Boolean)
          : input.value;

      renderPreview();
    });

    label.append(input);

    if (key === "image_url") {
      const uploadLabel = document.createElement("label");
      uploadLabel.className = "landing-upload-label";
      uploadLabel.textContent = "Enviar imagem";

      const upload = document.createElement("input");
      upload.type = "file";
      upload.accept = "image/jpeg,image/png,image/webp";

      upload.addEventListener("change", async () => {
        if (!upload.files?.[0]) return;

        const section = config.sections[sectionIndex];

        setStatus("Enviando imagem...");

        try {
          const imageUrl = await uploadImage(upload.files[0]);

          section.image_url = imageUrl;
          input.value = imageUrl;

          setStatus(
            "Imagem adicionada. Salve o rascunho para guardar as alterações."
          );

          renderPreview();
        } catch (error) {
          setStatus(error.message, true);
        } finally {
          upload.value = "";
        }
      });

      uploadLabel.append(upload);
      label.append(uploadLabel);
    }

    return label;
  }

  function makeGallery(section) {
    normalizeGallery(section);

    const container = document.createElement("div");
    container.className = "landing-gallery-editor";

    const title = document.createElement("h3");
    title.textContent = "Imagens do carrossel";
    container.append(title);

    const description = document.createElement("p");
    description.textContent =
      `Adicione até ${MAX_GALLERY_IMAGES} imagens. Atualmente: ${section.images.length}/${MAX_GALLERY_IMAGES}.`;

    container.append(description);

    const intervalLabel = document.createElement("label");
    intervalLabel.className = "landing-field";

    const intervalText = document.createElement("span");

    intervalText.textContent =
      `Tempo de troca: ${section.interval / 1000} segundos`;

    const interval = document.createElement("input");
    interval.type = "range";
    interval.min = String(MIN_INTERVAL);
    interval.max = String(MAX_INTERVAL);
    interval.step = "1000";
    interval.value = String(section.interval);

    interval.addEventListener("input", () => {
      section.interval = Number(interval.value);

      intervalText.textContent =
        `Tempo de troca: ${section.interval / 1000} segundos`;

      renderPreview();
    });

    intervalLabel.append(intervalText, interval);
    container.append(intervalLabel);

    section.images.forEach((url, index) => {
      const item = document.createElement("div");
      item.className = "landing-gallery-item";

      const name = document.createElement("strong");
      name.textContent = `Imagem ${index + 1}`;

      const image = document.createElement("img");
      image.src = url;
      image.alt = `Imagem ${index + 1}`;
      image.style.maxWidth = "180px";
      image.style.borderRadius = "12px";

      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "button secondary small";
      remove.textContent = "Remover imagem";

      remove.addEventListener("click", () => {
        section.images.splice(index, 1);

        renderSections();
        renderPreview();

        setStatus("Imagem removida do rascunho. Salve para confirmar.");
      });

      item.append(name, image, remove);
      container.append(item);
    });

    const upload = document.createElement("input");
    upload.type = "file";
    upload.accept = "image/jpeg,image/png,image/webp";
    upload.multiple = true;
    upload.disabled =
      section.images.length >= MAX_GALLERY_IMAGES;

    upload.addEventListener("change", async () => {
      const files = Array.from(upload.files || []);

      if (!files.length) return;

      if (
        section.images.length + files.length >
        MAX_GALLERY_IMAGES
      ) {
        setStatus(
          `O limite é de ${MAX_GALLERY_IMAGES} imagens. Você já tem ${section.images.length}.`,
          true
        );

        upload.value = "";
        return;
      }

      upload.disabled = true;

      let uploaded = 0;

      try {
        for (const file of files) {
          setStatus(
            `Enviando imagem ${uploaded + 1} de ${files.length}...`
          );

          const url = await uploadImage(file);

          section.images.push(url);
          uploaded++;
        }

        setStatus(
          `${uploaded} imagem(ns) adicionada(s) ao rascunho. Salve para confirmar.`
        );
      } catch (error) {
        if (uploaded > 0) {
          setStatus(
            `${uploaded} imagem(ns) foram adicionadas. A próxima falhou: ${error.message}`,
            true
          );
        } else {
          setStatus(error.message, true);
        }
      } finally {
        upload.value = "";

        renderSections();
        renderPreview();
      }
    });

    container.append(upload);

    return container;
  }

  function renderSections() {
    sectionsHost.replaceChildren();

    config.sections.forEach((section, index) => {
      if (section.type === "gallery") {
        normalizeGallery(section);
      }

      const card = document.createElement("fieldset");
      card.className = "landing-section-card";

      const legend = document.createElement("legend");
      legend.textContent =
        `${index + 1}. ${sectionNames[section.type] || section.type}`;

      card.append(legend);

      const actions = document.createElement("div");
      actions.className = "landing-section-actions";

      [
        ["↑", "Mover para cima", index - 1],
        ["↓", "Mover para baixo", index + 1]
      ].forEach(([text, title, target]) => {
        const button = document.createElement("button");

        button.type = "button";
        button.className = "button secondary small";
        button.textContent = text;
        button.title = title;

        button.disabled =
          target < 0 || target >= config.sections.length;

        button.addEventListener("click", () => {
          [
            config.sections[index],
            config.sections[target]
          ] = [
            config.sections[target],
            config.sections[index]
          ];

          renderSections();
          renderPreview();
        });

        actions.append(button);
      });

      const remove = document.createElement("button");

      remove.type = "button";
      remove.className = "button secondary small";
      remove.textContent = "Remover seção";
      remove.disabled = config.sections.length <= 1;

      remove.addEventListener("click", () => {
        config.sections.splice(index, 1);

        renderSections();
        renderPreview();
      });

      actions.append(remove);
      card.append(actions);

      Object.keys(section)
        .filter(key =>
          !["type", "images", "interval"].includes(key) &&
          !(section.type === "gallery" && key === "image_url")
        )
        .forEach(key => {
          card.append(makeField(index, key, section[key]));
        });

      if (section.type === "gallery") {
        card.append(makeGallery(section));
      }

      sectionsHost.append(card);
    });
  }

  function safeEmbed(value) {
    try {
      const url = new URL(value);
      const path = url.pathname.split("/").filter(Boolean);

      if (url.protocol !== "https:") return "";

      if (
        url.hostname === "youtu.be" &&
        /^[\w-]{6,20}$/.test(path[0] || "")
      ) {
        return `https://www.youtube-nocookie.com/embed/${path[0]}`;
      }

      if (
        url.hostname === "youtube.com" ||
        url.hostname.endsWith(".youtube.com")
      ) {
        const id = path[0] === "embed"
          ? path[1]
          : url.searchParams.get("v");

        return /^[\w-]{6,20}$/.test(id || "")
          ? `https://www.youtube-nocookie.com/embed/${id}`
          : "";
      }

      if (
        url.hostname === "vimeo.com" ||
        url.hostname.endsWith(".vimeo.com")
      ) {
        const id = path[path.length - 1];

        return /^\d+$/.test(id || "")
          ? `https://player.vimeo.com/video/${id}`
          : "";
      }
    } catch (_) {
      return "";
    }

    return "";
  }

  function previewLink(label, href, secondary = false) {
    if (!label) return null;

    const link = document.createElement("a");
    link.className = `button${secondary ? " secondary" : ""}`;
    link.textContent = label;

    try {
      const url = new URL(href || "/", location.origin);

      if (
        url.protocol !== "https:" &&
        url.origin !== location.origin
      ) {
        return null;
      }

      link.href = url.href;
    } catch (_) {
      return null;
    }

    return link;
  }

  function validImage(url) {
    return typeof url === "string" && (
      /^https:\/\//i.test(url) ||
      /^data:image\/jpeg;base64,/i.test(url)
    );
  }

  function renderPreview() {
    previewTimers.forEach(timer => clearInterval(timer));
    previewTimers = [];

    preview.replaceChildren();

    preview.style.setProperty(
      "--landing-primary", config.theme.primary
    );

    preview.style.setProperty(
      "--landing-secondary", config.theme.secondary
    );

    preview.style.setProperty(
      "--landing-accent", config.theme.accent
    );

    preview.style.setProperty(
      "--landing-radius", `${config.theme.radius}px`
    );

    preview.style.setProperty(
      "--landing-space", `${config.theme.section_spacing}px`
    );

    preview.dataset.font = config.theme.font;

    config.sections.forEach(section => {
      const block = document.createElement("section");
      block.className = `landing-block landing-${section.type}`;

      if (section.eyebrow) {
        const eyebrow = document.createElement("p");
        eyebrow.className = "eyebrow";
        eyebrow.textContent = section.eyebrow;
        block.append(eyebrow);
      }

      const heading = document.createElement(
        section.type === "hero" ? "h1" : "h2"
      );

      heading.textContent = section.title || "";
      block.append(heading);

      const body = document.createElement("p");
      body.textContent = section.body || "";
      block.append(body);

      const galleryImages = section.type === "gallery"
        ? (Array.isArray(section.images)
            ? section.images.filter(validImage)
            : [])
        : [];

      // Nas galerias, prioriza as imagens do carrossel.
      // O image_url antigo só aparece se não houver imagens novas.
      if (
        validImage(section.image_url) &&
        (section.type !== "gallery" || galleryImages.length === 0)
      ) {
        const image = document.createElement("img");
        image.className = "landing-image";
        image.src = section.image_url;
        image.alt = section.title || "";
        block.append(image);
      }

      if (section.type === "gallery" && galleryImages.length) {
        const image = document.createElement("img");
        image.className = "landing-image";
        image.src = galleryImages[0];
        image.alt = section.title || "Imagem do carrossel";

        block.append(image);

        if (galleryImages.length > 1) {
          let current = 0;

          const controls = document.createElement("div");
          controls.className = "home-actions";

          const previous = document.createElement("button");
          previous.type = "button";
          previous.className = "button secondary small";
          previous.textContent = "←";
          previous.setAttribute("aria-label", "Imagem anterior");

          const next = document.createElement("button");
          next.type = "button";
          next.className = "button secondary small";
          next.textContent = "→";
          next.setAttribute("aria-label", "Próxima imagem");

          const counter = document.createElement("span");

          function show(index) {
            current =
              (index + galleryImages.length) % galleryImages.length;

            image.src = galleryImages[current];

            counter.textContent =
              `${current + 1} / ${galleryImages.length}`;
          }

          previous.addEventListener("click", () => {
            show(current - 1);
          });

          next.addEventListener("click", () => {
            show(current + 1);
          });

          controls.append(previous, counter, next);
          block.append(controls);

          show(0);

          const interval = Math.min(
            MAX_INTERVAL,
            Math.max(
              MIN_INTERVAL,
              Number(section.interval) || 5000
            )
          );

          previewTimers.push(
            setInterval(() => {
              if (!previewWrap.hidden) {
                show(current + 1);
              }
            }, interval)
          );
        }
      }

      if (section.items?.length) {
        const list = document.createElement("ul");
        list.className = "landing-items";

        section.items.forEach(text => {
          const item = document.createElement("li");
          item.textContent = text;
          list.append(item);
        });

        block.append(list);
      }

      if (section.video_url) {
        const embed = safeEmbed(section.video_url);

        if (embed) {
          const holder = document.createElement("div");
          holder.className = "landing-video";

          const frame = document.createElement("iframe");
          frame.src = embed;
          frame.title = section.title || "Vídeo";
          frame.loading = "lazy";
          frame.allowFullscreen = true;

          holder.append(frame);
          block.append(holder);
        }
      }

      const actions = document.createElement("div");
      actions.className = "home-actions";

      const first = previewLink(
        section.button_label,
        section.button_url
      );

      const second = previewLink(
        section.secondary_label,
        section.secondary_url,
        true
      );

      if (first) actions.append(first);
      if (second) actions.append(second);

      if (actions.childNodes.length) {
        block.append(actions);
      }

      preview.append(block);
    });
  }

  async function post(action, payload) {
    const response = await fetch(`/admin/landing/${action}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": csrf
      },
      body: JSON.stringify(payload || {})
    });

    let result;

    try {
      result = await response.json();
    } catch (_) {
      throw new Error(
        "O servidor retornou uma resposta inválida."
      );
    }

    if (!response.ok) {
      throw new Error(
        result.error || "Não foi possível salvar a página."
      );
    }

    return result;
  }

  root.querySelectorAll("[data-theme]").forEach(input => {
    input.addEventListener("input", () => {
      const key = input.dataset.theme;

      config.theme[key] =
        input.type === "checkbox"
          ? input.checked
          : ["radius", "section_spacing"].includes(key)
            ? Number(input.value)
            : input.value;

      const output = root.querySelector(
        `[data-output="${key}"]`
      );

      if (output) {
        output.value = `${input.value} px`;
      }

      renderPreview();
    });
  });

  root.querySelector("[data-add-section]")
    .addEventListener("change", event => {
      const kind = event.target.value;

      if (!kind || !sectionDefaults[kind]) return;

      if (config.sections.length >= 20) {
        setStatus("Limite de 20 seções atingido.", true);
        event.target.value = "";
        return;
      }

      config.sections.push(clone(sectionDefaults[kind]));

      event.target.value = "";

      renderSections();
      renderPreview();
    });

  root.querySelectorAll("[data-action]").forEach(button => {
    button.addEventListener("click", async () => {
      const action = button.dataset.action;

      try {
        if (action === "preview") {
          previewWrap.hidden = false;
          button.setAttribute("aria-pressed", "true");

          renderPreview();

          preview.scrollIntoView({
            behavior: "smooth",
            block: "start"
          });

          return;
        }

        if (action === "cancel" || action === "reset") {
          const message = action === "cancel"
            ? "Descartar o rascunho e voltar à versão publicada?"
            : "Restaurar o conteúdo padrão no rascunho?";

          if (!window.confirm(message)) return;

          button.disabled = true;

          const result = await post(
            action === "cancel" ? "cancelar" : "restaurar"
          );

          config = result.config;

          applyThemeControls();
          renderSections();
          renderPreview();

          setStatus(result.message);
          return;
        }

        if (
          action === "publish" &&
          !window.confirm("Publicar as alterações agora?")
        ) {
          return;
        }

        button.disabled = true;

        const result = await post(
          action === "publish" ? "publicar" : "salvar",
          config
        );

        setStatus(result.message);
      } catch (error) {
        setStatus(error.message, true);
      } finally {
        button.disabled = false;
      }
    });
  });

  root.querySelector("[data-preview-close]")
    .addEventListener("click", () => {
      previewWrap.hidden = true;

      root.querySelector('[data-action="preview"]')
        .setAttribute("aria-pressed", "false");
    });

  // Garante que galerias antigas também recebam os valores padrão.
  config.sections.forEach(section => {
    if (section.type === "gallery") {
      normalizeGallery(section);
    }
  });

  applyThemeControls();
  renderSections();
  renderPreview();
})();
