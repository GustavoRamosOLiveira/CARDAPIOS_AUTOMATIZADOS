(() => {
  const root = document.querySelector("[data-editor]");
  if (!root) return;
  const status = root.querySelector("[data-status]");
  const sectionsHost = root.querySelector("[data-sections]");
  const preview = root.querySelector("[data-preview]");
  const previewWrap = root.querySelector("[data-preview-wrap]");
  let config = JSON.parse(root.querySelector("[data-initial]").textContent);
  const sectionDefaults = {
    hero: {type:"hero", eyebrow:"", title:"Nova seção", body:"Escreva uma apresentação curta.", image_url:"", button_label:"", button_url:"/entrar", secondary_label:"", secondary_url:"/#planos"},
    features: {type:"features", eyebrow:"", title:"Benefícios", body:"", items:["Um benefício para seus clientes"]},
    text: {type:"text", eyebrow:"", title:"Uma nova seção", body:"Conte sua história.", items:[], image_url:""},
    gallery: {type:"gallery", eyebrow:"", title:"Imagem", body:"", image_url:""},
    video: {type:"video", eyebrow:"", title:"Vídeo", body:"", video_url:""},
    cta: {type:"cta", eyebrow:"", title:"Vamos começar?", body:"Conheça os planos disponíveis.", button_label:"Ver planos", button_url:"/#planos"}
  };
  const labels = {eyebrow:"Linha de apoio", title:"Título", body:"Descrição", image_url:"Endereço HTTPS da imagem", video_url:"Link do YouTube ou Vimeo", button_label:"Texto do botão", button_url:"Link do botão", secondary_label:"Texto do segundo botão", secondary_url:"Link do segundo botão", items:"Lista (um item por linha)"};
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const clone = value => JSON.parse(JSON.stringify(value));

  function setStatus(message, error = false) {
    status.textContent = message;
    status.classList.toggle("is-error", error);
  }
  function applyThemeControls() {
    root.querySelectorAll("[data-theme]").forEach(input => {
      const key = input.dataset.theme;
      input.value = config.theme[key];
      if (input.type === "checkbox") input.checked = Boolean(config.theme[key]);
      const output = root.querySelector(`[data-output="${key}"]`);
      if (output) output.value = `${config.theme[key]}${key === "radius" ? " px" : " px"}`;
    });
  }
  function makeField(sectionIndex, key, value) {
    const label = document.createElement("label");
    label.className = "landing-field";
    label.textContent = labels[key] || key;
    let input;
    if (key === "body" || key === "items") {
      input = document.createElement("textarea");
      input.rows = key === "body" ? 3 : 4;
      input.value = key === "items" ? value.join("\n") : value;
    } else {
      input = document.createElement("input");
      input.type = "text";
      input.maxLength = key === "title" ? 180 : 1500;
      input.value = value;
    }
    input.addEventListener("input", () => {
      config.sections[sectionIndex][key] = key === "items"
        ? input.value.split("\n").map(item => item.trim()).filter(Boolean)
        : input.value;
      renderPreview();
    });
    label.append(input);
    if (key === "image_url") {
      const uploadLabel = document.createElement("label");
      uploadLabel.className = "landing-upload-label";
      uploadLabel.textContent = "Ou envie uma imagem (JPEG, PNG ou WebP; até 1,5 MB)";
      const upload = document.createElement("input");
      upload.type = "file";
      upload.accept = "image/jpeg,image/png,image/webp";
      upload.addEventListener("change", async () => {
        if (!upload.files?.[0]) return;
        const form = new FormData();
        form.append("image", upload.files[0]);
        setStatus("Validando e preparando a imagem…");
        try {
          const response = await fetch("/admin/landing/imagem", {method:"POST", headers:{"X-CSRFToken":csrf}, body:form});
          const result = await response.json();
          if (!response.ok) throw new Error(result.error || "Não foi possível enviar a imagem.");
          config.sections[sectionIndex].image_url = result.image_url;
          input.value = result.image_url;
          setStatus("Imagem adicionada ao rascunho. Salve para manter a alteração.");
          renderPreview();
        } catch (error) { setStatus(error.message, true); }
      });
      uploadLabel.append(upload);
      label.append(uploadLabel);
    }
    return label;
  }
  function renderSections() {
    sectionsHost.replaceChildren();
    config.sections.forEach((section, index) => {
      const card = document.createElement("fieldset");
      card.className = "landing-section-card";
      const legend = document.createElement("legend");
      legend.textContent = `${index + 1}. ${section.type === "hero" ? "Capa" : section.type === "features" ? "Benefícios" : section.type === "gallery" ? "Imagem" : section.type === "video" ? "Vídeo" : section.type === "cta" ? "Convite final" : "Texto e imagem"}`;
      card.append(legend);
      const actions = document.createElement("div");
      actions.className = "landing-section-actions";
      [["↑", "Mover para cima", index - 1], ["↓", "Mover para baixo", index + 1]].forEach(([text, title, target]) => {
        const button = document.createElement("button"); button.type = "button"; button.className = "button secondary small"; button.textContent = text; button.title = title; button.disabled = target < 0 || target >= config.sections.length;
        button.addEventListener("click", () => { [config.sections[index], config.sections[target]] = [config.sections[target], config.sections[index]]; renderSections(); renderPreview(); }); actions.append(button);
      });
      const remove = document.createElement("button"); remove.type = "button"; remove.className = "button secondary small"; remove.textContent = "Remover seção"; remove.addEventListener("click", () => { config.sections.splice(index, 1); renderSections(); renderPreview(); }); actions.append(remove);
      card.append(actions);
      Object.keys(section).filter(key => key !== "type").forEach(key => card.append(makeField(index, key, section[key])));
      sectionsHost.append(card);
    });
  }
  function safeEmbed(value) {
    try {
      const url = new URL(value);
      const path = url.pathname.split("/").filter(Boolean);
      if (url.protocol !== "https:") return "";
      if (url.hostname === "youtu.be" && /^[\w-]{6,20}$/.test(path[0] || "")) return `https://www.youtube-nocookie.com/embed/${path[0]}`;
      if ((url.hostname === "youtube.com" || url.hostname.endsWith(".youtube.com"))) { const id = path[0] === "embed" ? path[1] : url.searchParams.get("v"); return /^[\w-]{6,20}$/.test(id || "") ? `https://www.youtube-nocookie.com/embed/${id}` : ""; }
      if ((url.hostname === "vimeo.com" || url.hostname.endsWith(".vimeo.com")) && /^\d+$/.test(path[path.length - 1] || "")) return `https://player.vimeo.com/video/${path[path.length - 1]}`;
    } catch (_) { return ""; }
    return "";
  }
  function previewLink(label, href, secondary = false) {
    if (!label) return null;
    const link = document.createElement("a"); link.className = `button${secondary ? " secondary" : ""}`; link.textContent = label;
    try { const url = new URL(href || "/", location.origin); if (url.protocol === "https:") link.href = url.href; else if (url.origin === location.origin) link.href = url.href; else return null; } catch (_) { return null; }
    return link;
  }
  function renderPreview() {
    preview.replaceChildren();
    preview.style.setProperty("--landing-primary", config.theme.primary);
    preview.style.setProperty("--landing-secondary", config.theme.secondary);
    preview.style.setProperty("--landing-accent", config.theme.accent);
    preview.style.setProperty("--landing-radius", `${config.theme.radius}px`);
    preview.style.setProperty("--landing-space", `${config.theme.section_spacing}px`);
    preview.dataset.font = config.theme.font;
    config.sections.forEach(section => {
      const block = document.createElement("section"); block.className = `landing-block landing-${section.type}`;
      if (section.eyebrow) { const eyebrow = document.createElement("p"); eyebrow.className = "eyebrow"; eyebrow.textContent = section.eyebrow; block.append(eyebrow); }
      const heading = document.createElement(section.type === "hero" ? "h1" : "h2"); heading.textContent = section.title; block.append(heading);
      const body = document.createElement("p"); body.textContent = section.body; block.append(body);
      if (section.image_url && (/^https:\/\//i.test(section.image_url) || /^data:image\/jpeg;base64,/i.test(section.image_url))) { const image = document.createElement("img"); image.className = "landing-image"; image.src = section.image_url; image.alt = "Imagem de prévia"; block.append(image); }
      if (section.items?.length) { const list = document.createElement("ul"); list.className = "landing-items"; section.items.forEach(text => { const item = document.createElement("li"); item.textContent = text; list.append(item); }); block.append(list); }
      if (section.video_url) { const embed = safeEmbed(section.video_url); if (embed) { const holder = document.createElement("div"); holder.className = "landing-video"; const frame = document.createElement("iframe"); frame.src = embed; frame.title = section.title; frame.loading = "lazy"; holder.append(frame); block.append(holder); } }
      const actions = document.createElement("div"); actions.className = "home-actions";
      const first = previewLink(section.button_label, section.button_url); const second = previewLink(section.secondary_label, section.secondary_url, true); if (first) actions.append(first); if (second) actions.append(second); if (actions.childNodes.length) block.append(actions);
      preview.append(block);
    });
  }
  async function post(action, payload) {
    const response = await fetch(`/admin/landing/${action}`, {method:"POST", headers:{"Content-Type":"application/json", "X-CSRFToken":csrf}, body:JSON.stringify(payload || {})});
    const result = await response.json(); if (!response.ok) throw new Error(result.error || "Não foi possível salvar a página."); return result;
  }
  root.querySelectorAll("[data-theme]").forEach(input => input.addEventListener("input", () => {
    const key = input.dataset.theme;
    config.theme[key] = input.type === "checkbox" ? input.checked : ["radius", "section_spacing"].includes(key) ? Number(input.value) : input.value;
    const output = root.querySelector(`[data-output="${key}"]`); if (output) output.value = `${input.value} px`;
    renderPreview();
  }));
  root.querySelector("[data-add-section]").addEventListener("change", event => { const kind = event.target.value; if (!kind) return; if (config.sections.length >= 20) { setStatus("A página pode ter no máximo 20 seções.", true); event.target.value = ""; return; } config.sections.push(clone(sectionDefaults[kind])); event.target.value = ""; renderSections(); renderPreview(); });
  root.querySelectorAll("[data-action]").forEach(button => button.addEventListener("click", async () => {
    const action = button.dataset.action;
    try {
      if (action === "preview") { previewWrap.hidden = false; button.setAttribute("aria-pressed", "true"); renderPreview(); preview.scrollIntoView({behavior:"smooth", block:"start"}); return; }
      if (action === "cancel" || action === "reset") {
        const prompt = action === "cancel" ? "Descartar o rascunho e voltar à versão publicada?" : "Restaurar o conteúdo padrão no rascunho? A versão publicada continuará no ar até uma nova publicação.";
        if (!window.confirm(prompt)) return;
        const result = await post(action === "cancel" ? "cancelar" : "restaurar"); config = result.config; applyThemeControls(); renderSections(); renderPreview(); setStatus(result.message); return;
      }
      if (action === "publish" && !window.confirm("Publicar agora as alterações da landing page?")) return;
      const result = await post(action === "publish" ? "publicar" : "salvar", config);
      setStatus(result.message);
    } catch (error) { setStatus(error.message, true); }
  }));
  root.querySelector("[data-preview-close]").addEventListener("click", () => { previewWrap.hidden = true; root.querySelector('[data-action="preview"]').setAttribute("aria-pressed", "false"); });
  applyThemeControls(); renderSections(); renderPreview();
})();
