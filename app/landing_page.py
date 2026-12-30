
"""Configuração e validação da landing page pública."""

import json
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
        {
            "type": "hero",
            "eyebrow": "Apresentação comercial",
            "title": "Um cardápio digital prático para o seu estabelecimento.",
            "body": "Organize seus produtos em uma página própria, compartilhe com seus clientes e acompanhe os pedidos em um painel simples de usar.",
            "image_url": "",
            "button_label": "Acessar a plataforma",
            "button_url": "/entrar",
            "secondary_label": "Conhecer os planos",
            "secondary_url": "/#planos",
        },
        {
            "type": "features",
            "eyebrow": "Do cadastro ao pedido",
            "title": "Como funciona, passo a passo",
            "body": "Uma visão clara para quem administra o restaurante e para quem faz o pedido.",
            "items": [
                "Organize produtos e categorias em um painel simples.",
                "Compartilhe o cardápio digital por um link.",
                "Receba pedidos encaminhados pelo WhatsApp.",
            ],
        },
        {
            "type": "gallery",
            "eyebrow": "Visão da plataforma",
            "title": "Mostre sua experiência",
            "body": "Adicione imagens para apresentar o painel e o cardápio.",
            "image_url": "",
            "images": [],
            "interval": 5000,
        },
        {
            "type": "video",
            "eyebrow": "Demonstrações",
            "title": "Veja a plataforma em ação",
            "body": "Adicione um vídeo do YouTube ou Vimeo para apresentar seus recursos.",
            "video_url": "",
        },
        {
            "type": "cta",
            "eyebrow": "Comece hoje",
            "title": "Conheça os planos",
            "body": "Veja as opções disponíveis e os recursos oferecidos em cada plano.",
            "button_label": "Ver planos atuais",
            "button_url": "/#planos",
        },
    ],
}

SECTION_FIELDS = {
    "hero": {
        "eyebrow", "title", "body", "image_url",
        "button_label", "button_url",
        "secondary_label", "secondary_url",
    },
    "features": {
        "eyebrow", "title", "body", "items",
    },
    "gallery": {
        "eyebrow", "title", "body", "image_url",
    },
    "video": {
        "eyebrow", "title", "body", "video_url",
    },
    "text": {
        "eyebrow", "title", "body", "items", "image_url",
    },
    "cta": {
        "eyebrow", "title", "body",
        "button_label", "button_url",
    },
}

THEME_FIELDS = {
    "primary",
    "secondary",
    "accent",
    "font",
    "radius",
    "section_spacing",
    "shadow",
}

MAX_CONFIG_BYTES = 3_500_000
MAX_IMAGE_URL_LENGTH = 1_500_000
MAX_GALLERY_IMAGES = 8


def validate_image_url(value):
    if not isinstance(value, str):
        raise ValueError("Imagem inválida.")

    value = value.strip()

    if not value:
        return ""

    if len(value) > MAX_IMAGE_URL_LENGTH:
        raise ValueError("A imagem ultrapassou o tamanho permitido.")

    if value.startswith("data:image/jpeg;base64,"):
        if not re.fullmatch(
            r"data:image/jpeg;base64,[A-Za-z0-9+/]+={0,2}",
            value,
        ):
            raise ValueError("Imagem enviada pelo editor inválida.")

        return value

    parsed = urlsplit(value)

    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError(
            "Use uma URL HTTPS ou envie uma imagem pelo editor."
        )

    return value


def validate_button_url(value):
    if not isinstance(value, str) or len(value) > 1500:
        raise ValueError("Link de botão inválido.")

    value = value.strip()

    if not value:
        return ""

    if (
        value.startswith("/")
        and not value.startswith("//")
        and "\\" not in value
    ):
        return value

    parsed = urlsplit(value)

    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Use um link interno ou uma URL HTTPS.")

    return value


def validate_video_url(value):
    if not isinstance(value, str) or len(value) > 1500:
        raise ValueError("Link de vídeo inválido.")

    value = value.strip()

    if not value:
        return ""

    parsed = urlsplit(value)
    host = (parsed.hostname or "").lower()

    allowed = (
        host == "youtu.be"
        or host == "youtube.com"
        or host.endswith(".youtube.com")
        or host == "vimeo.com"
        or host.endswith(".vimeo.com")
    )

    if (
        parsed.scheme != "https"
        or not allowed
        or parsed.username
        or parsed.password
    ):
        raise ValueError(
            "Vídeos devem vir do YouTube ou Vimeo por HTTPS."
        )

    return value


def validate_landing_page(config):
    """Valida e normaliza a configuração da página."""

    if not isinstance(config, dict):
        raise ValueError("Configuração inválida.")

    if set(config) != {"theme", "sections"}:
        raise ValueError("A configuração da página está inválida.")

    theme = config["theme"]
    sections = config["sections"]

    if not isinstance(theme, dict) or set(theme) != THEME_FIELDS:
        raise ValueError("As opções visuais estão inválidas.")

    colors = {}

    for key in ("primary", "secondary", "accent"):
        value = theme[key]

        if not isinstance(value, str) or not re.fullmatch(
            r"#[0-9a-fA-F]{6}", value
        ):
            raise ValueError("Cor hexadecimal inválida.")

        colors[key] = value.lower()

    if not isinstance(theme["font"], str) or theme["font"] not in (
    "system", "serif", "rounded"
):
        raise ValueError("Fonte inválida.")

    if type(theme["radius"]) is not int or not 0 <= theme["radius"] <= 40:
        raise ValueError("Arredondamento inválido.")

    if (
        type(theme["section_spacing"]) is not int
        or not 24 <= theme["section_spacing"] <= 120
    ):
        raise ValueError("Espaçamento inválido.")

    if not isinstance(theme["shadow"], bool):
        raise ValueError("Opção de sombra inválida.")

    if not isinstance(sections, list) or not 1 <= len(sections) <= 20:
        raise ValueError("A página precisa ter entre 1 e 20 seções.")

    normalized = []

    for section in sections:
        if not isinstance(section, dict):
            raise ValueError("Seção inválida.")

        kind = section.get("type")

        if kind not in SECTION_FIELDS:
            raise ValueError("Tipo de seção inválido.")

        required = SECTION_FIELDS[kind] | {"type"}
        optional = {"images", "interval"} if kind == "gallery" else set()

        if not required.issubset(section):
            raise ValueError("Faltam campos na seção.")

        if set(section) - required - optional:
            raise ValueError("A seção possui campos inválidos.")

        item = {"type": kind}

        text_fields = required - {
            "type",
            "items",
            "image_url",
            "video_url",
            "button_url",
            "secondary_url",
        }

        for key in text_fields:
            value = section[key]
            limit = 500 if key == "body" else 180

            if not isinstance(value, str) or len(value) > limit:
                raise ValueError("Um texto ultrapassou o limite.")

            item[key] = value.strip()

        if "items" in required:
            values = section["items"]

            if not isinstance(values, list) or len(values) > 12:
                raise ValueError("Lista de itens inválida.")

            if any(
                not isinstance(value, str) or len(value) > 180
                for value in values
            ):
                raise ValueError("Item inválido.")

            item["items"] = [
                value.strip()
                for value in values
                if value.strip()
            ]

        if "image_url" in required:
            item["image_url"] = validate_image_url(
                section["image_url"]
            )

        if "video_url" in required:
            item["video_url"] = validate_video_url(
                section["video_url"]
            )

        for key in ("button_url", "secondary_url"):
            if key in required:
                item[key] = validate_button_url(section[key])

        if kind == "gallery":
            images = section.get("images", [])

            if (
                not isinstance(images, list)
                or len(images) > MAX_GALLERY_IMAGES
            ):
                raise ValueError("A galeria aceita até 8 imagens.")

            clean_images = []

            for image in images:
                validated_image = validate_image_url(image)

                if validated_image:
                    clean_images.append(validated_image)

            item["images"] = clean_images

            interval = section.get("interval", 5000)

            if (
                type(interval) is not int
                or not 2000 <= interval <= 15000
            ):
                raise ValueError(
                    "O intervalo deve ficar entre 2 e 15 segundos."
                )

            item["interval"] = interval

        normalized.append(item)

    result = {
        "theme": {
            **colors,
            "font": theme["font"],
            "radius": theme["radius"],
            "section_spacing": theme["section_spacing"],
            "shadow": theme["shadow"],
        },
        "sections": normalized,
    }

    size = len(
        json.dumps(result, ensure_ascii=False).encode("utf-8")
    )

    if size > MAX_CONFIG_BYTES:
        raise ValueError("O conteúdo da página é muito grande.")

    return result


def video_embed_url(value):
    """Converte links em endereços seguros para iframe."""

    parsed = urlsplit(value or "")
    host = (parsed.hostname or "").lower()

    if host == "youtu.be":
        video_id = parsed.path.strip("/").split("/")[0]

        if re.fullmatch(r"[A-Za-z0-9_-]{6,20}", video_id):
            return f"https://www.youtube-nocookie.com/embed/{video_id}"

        return ""

    if host == "youtube.com" or host.endswith(".youtube.com"):
        if "/embed/" in parsed.path:
            video_id = parsed.path.split("/embed/")[-1].split("/")[0]
        else:
            video_id = next(
                (
                    part[2:]
                    for part in parsed.query.split("&")
                    if part.startswith("v=")
                ),
                "",
            )

        if re.fullmatch(r"[A-Za-z0-9_-]{6,20}", video_id):
            return f"https://www.youtube-nocookie.com/embed/{video_id}"

        return ""

    if host == "vimeo.com" or host.endswith(".vimeo.com"):
        video_id = parsed.path.strip("/").split("/")[-1]

        if video_id.isdigit():
            return f"https://player.vimeo.com/video/{video_id}"

    return ""
