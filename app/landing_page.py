"""Safe defaults and validation for the public marketing page configuration."""

import re
from urllib.parse import urlsplit


DEFAULT_LANDING_PAGE = {
    "theme": {
        "primary": "#176b52",
        "secondary": "#f4a261",
        "accent": "#f7c948",
        "font": "system",
        "radius": 22,
        "section_spacing": 56,
        "shadow": True,
    },
    "sections": [
        {"type": "hero", "eyebrow": "Apresentação comercial", "title": "Um cardápio digital prático para o seu estabelecimento.", "body": "Organize seus produtos em uma página própria, compartilhe com seus clientes e acompanhe os pedidos em um painel simples de usar.", "image_url": "", "button_label": "Acessar a plataforma", "button_url": "/entrar", "secondary_label": "Conhecer os planos", "secondary_url": "/#planos"},
        {"type": "features", "eyebrow": "Do cadastro ao pedido", "title": "Como funciona, passo a passo", "body": "Uma visão clara para quem administra o restaurante e para quem faz o pedido.", "items": ["Organize produtos e categorias em um painel simples.", "Compartilhe o cardápio digital por um link.", "Receba pedidos encaminhados pelo WhatsApp."]},
        {"type": "gallery", "eyebrow": "Visão da plataforma", "title": "Mostre sua experiência", "body": "Adicione imagens para apresentar o painel e o cardápio.", "image_url": ""},
        {"type": "video", "eyebrow": "Demonstrações", "title": "Veja a plataforma em ação", "body": "Adicione um vídeo do YouTube ou Vimeo para apresentar seus recursos.", "video_url": ""},
        {"type": "cta", "eyebrow": "Comece hoje", "title": "Conheça os planos", "body": "Veja as opções disponíveis e os recursos oferecidos em cada plano.", "button_label": "Ver planos atuais", "button_url": "/#planos"},
    ],
}

SECTION_FIELDS = {
    "hero": {"eyebrow", "title", "body", "image_url", "button_label", "button_url", "secondary_label", "secondary_url"},
    "features": {"eyebrow", "title", "body", "items"},
    "gallery": {"eyebrow", "title", "body", "image_url"},
    "video": {"eyebrow", "title", "body", "video_url"},
    "text": {"eyebrow", "title", "body", "items", "image_url"},
    "cta": {"eyebrow", "title", "body", "button_label", "button_url"},
}
THEME_FIELDS = {"primary", "secondary", "accent", "font", "radius", "section_spacing", "shadow"}
MAX_CONFIG_BYTES = 1_800_000


def validate_landing_page(config):
    """Return a normalized JSON-safe config or raise ValueError."""
    if not isinstance(config, dict) or set(config) != {"theme", "sections"}:
        raise ValueError("A configuração da página está inválida.")
    theme = config["theme"]
    sections = config["sections"]
    if not isinstance(theme, dict) or set(theme) != THEME_FIELDS:
        raise ValueError("As opções visuais estão inválidas.")
    colors = {}
    for key in ("primary", "secondary", "accent"):
        value = theme[key]
        if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
            raise ValueError("Use cores no formato hexadecimal de seis dígitos.")
        colors[key] = value.lower()
    if theme["font"] not in {"system", "serif", "rounded"}:
        raise ValueError("A fonte selecionada não é permitida.")
    if isinstance(theme["radius"], bool) or not isinstance(theme["radius"], int) or not 0 <= theme["radius"] <= 40:
        raise ValueError("O arredondamento deve ficar entre 0 e 40.")
    if isinstance(theme["section_spacing"], bool) or not isinstance(theme["section_spacing"], int) or not 24 <= theme["section_spacing"] <= 120:
        raise ValueError("O espaçamento deve ficar entre 24 e 120.")
    if not isinstance(theme["shadow"], bool):
        raise ValueError("A opção de sombra está inválida.")
    if not isinstance(sections, list) or not 1 <= len(sections) <= 20:
        raise ValueError("A página precisa ter entre 1 e 20 seções.")
    normalized = []
    for section in sections:
        if not isinstance(section, dict) or section.get("type") not in SECTION_FIELDS:
            raise ValueError("Há uma seção inválida.")
        kind = section["type"]
        allowed = SECTION_FIELDS[kind] | {"type"}
        if set(section) != allowed:
            raise ValueError("Os campos de uma seção não são válidos.")
        item = {"type": kind}
        for key in allowed - {"type", "items", "image_url", "video_url", "button_url", "secondary_url"}:
            value = section[key]
            limit = 180 if key.endswith("label") or key == "eyebrow" else 500 if key == "body" else 180
            if not isinstance(value, str) or len(value) > limit:
                raise ValueError("Um texto ultrapassou o limite permitido.")
            item[key] = value.strip()
        if "items" in allowed:
            values = section["items"]
            if not isinstance(values, list) or len(values) > 12 or any(not isinstance(v, str) or len(v) > 180 for v in values):
                raise ValueError("A lista de itens está inválida.")
            item["items"] = [value.strip() for value in values if value.strip()]
        for key in allowed & {"image_url", "video_url", "button_url", "secondary_url"}:
            value = section[key]
            if not isinstance(value, str) or len(value) > 1_500:
                raise ValueError("Um endereço informado é inválido.")
            value = value.strip()
            if key in {"image_url", "video_url"} and value:
                parsed = urlsplit(value)
                if key == "image_url":
                    is_data_image = bool(re.fullmatch(r"data:image/jpeg;base64,[A-Za-z0-9+/=]+", value)) and len(value) <= 1_500_000
                    if not is_data_image and (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password):
                        raise ValueError("Imagens devem usar uma URL HTTPS ou um arquivo enviado pelo editor.")
                else:
                    host = (parsed.hostname or "").lower()
                    if parsed.scheme != "https" or not (
                        host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")
                        or host == "vimeo.com" or host.endswith(".vimeo.com")
                    ):
                        raise ValueError("Vídeos devem vir do YouTube ou Vimeo por HTTPS.")
            elif key in {"button_url", "secondary_url"} and value:
                parsed = urlsplit(value)
                if value.startswith("/") and not value.startswith("//") and "\\" not in value:
                    pass
                elif parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                    raise ValueError("Os botões aceitam links internos ou URLs HTTPS.")
            item[key] = value
        normalized.append(item)
    result = {"theme": {**colors, "font": theme["font"], "radius": theme["radius"], "section_spacing": theme["section_spacing"], "shadow": theme["shadow"]}, "sections": normalized}
    import json
    if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > MAX_CONFIG_BYTES:
        raise ValueError("O conteúdo da página é muito grande.")
    return result


def video_embed_url(value):
    """Convert supported YouTube/Vimeo links to their fixed embed hosts."""
    parsed = urlsplit(value or "")
    host = (parsed.hostname or "").lower()
    if host == "youtu.be":
        video_id = parsed.path.strip("/").split("/")[0]
        return f"https://www.youtube-nocookie.com/embed/{video_id}" if re.fullmatch(r"[A-Za-z0-9_-]{6,20}", video_id) else ""
    if host == "youtube.com" or host.endswith(".youtube.com"):
        video_id = parsed.path.split("/embed/")[-1].split("/")[0] if "/embed/" in parsed.path else next((part[2:] for part in parsed.query.split("&") if part.startswith("v=")), "")
        return f"https://www.youtube-nocookie.com/embed/{video_id}" if re.fullmatch(r"[A-Za-z0-9_-]{6,20}", video_id) else ""
    if host == "vimeo.com" or host.endswith(".vimeo.com"):
        video_id = parsed.path.strip("/").split("/")[-1]
        return f"https://player.vimeo.com/video/{video_id}" if video_id.isdigit() else ""
    return ""
