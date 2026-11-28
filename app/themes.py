import re


THEMES = {
    "modern-light": {
        "name": "Moderno Claro",
        "mode": "light",
        "primary": "#256D56",
        "secondary": "#587166",
        "background": "#F3F7F4",
        "text": "#1D2924",
        "button": "#256D56",
        "highlight": "#E7A63D",
        "card": "#FFFFFF",
        "card_style": "rounded",
    },
    "modern-dark": {
        "name": "Moderno Escuro",
        "mode": "dark",
        "primary": "#34D399",
        "secondary": "#A7C9B9",
        "background": "#101815",
        "text": "#F0F7F3",
        "button": "#087A59",
        "highlight": "#F5BE55",
        "card": "#1C2923",
        "card_style": "rounded",
    },
    "elegant": {
        "name": "Elegante",
        "mode": "light",
        "primary": "#713B48",
        "secondary": "#846D5B",
        "background": "#F7F2EE",
        "text": "#302622",
        "button": "#713B48",
        "highlight": "#C49A61",
        "card": "#FFFCF8",
        "card_style": "square",
    },
    "vibrant": {
        "name": "Vibrante",
        "mode": "light",
        "primary": "#C3422F",
        "secondary": "#5146A5",
        "background": "#FFF6EE",
        "text": "#312521",
        "button": "#C3422F",
        "highlight": "#F1B928",
        "card": "#FFFFFF",
        "card_style": "rounded",
    },
    "minimal": {
        "name": "Minimalista",
        "mode": "light",
        "primary": "#343A40",
        "secondary": "#737B82",
        "background": "#F5F6F7",
        "text": "#202428",
        "button": "#343A40",
        "highlight": "#91A3A0",
        "card": "#FFFFFF",
        "card_style": "square",
    },
    "gourmet": {
        "name": "Gourmet",
        "mode": "light",
        "primary": "#3D5142",
        "secondary": "#856649",
        "background": "#F4EFE5",
        "text": "#2C2B23",
        "button": "#3D5142",
        "highlight": "#B77A42",
        "card": "#FFFCF5",
        "card_style": "rounded",
    },
}

COLOR_FIELDS = ("primary", "secondary", "background", "text", "button", "highlight", "card")
_LEGACY_PRESETS = {
    "sage": "modern-light",
    "terracotta": "vibrant",
    "midnight": "modern-dark",
}
_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}\Z")


def build_theme(preset="modern-light", mode=None):
    preset = _LEGACY_PRESETS.get(preset, preset)
    if preset not in THEMES:
        preset = "modern-light"
    mode = mode if mode in ("light", "dark") else THEMES[preset]["mode"]
    theme = dict(THEMES[preset])
    theme["preset"] = preset
    theme["mode"] = mode
    if mode == "dark":
        theme.update(
            background="#121917",
            text="#F1F5F2",
            secondary="#B5C2BA",
            card="#202A25",
        )
    return theme


def normalize_theme(value):
    value = value if isinstance(value, dict) else {}
    preset = value.get("preset")
    mode = value.get("mode")
    legacy_theme = not preset or preset in _LEGACY_PRESETS
    if not preset:
        legacy_primary = value.get("primary", "").lower() if isinstance(value.get("primary"), str) else ""
        preset = {
            "#315c4b": "modern-light",
            "#9d4e36": "vibrant",
            "#24324a": "modern-dark",
        }.get(legacy_primary, "modern-light")
    preset = _LEGACY_PRESETS.get(preset, preset)
    if legacy_theme and mode not in ("light", "dark"):
        mode = "light"
    theme = build_theme(preset, mode)
    for field in COLOR_FIELDS:
        color = value.get(field)
        if isinstance(color, str) and _HEX_COLOR.fullmatch(color):
            theme[field] = color
    theme["logo_url"] = value.get("logo_url", "") if isinstance(value.get("logo_url", ""), str) else ""
    theme["banner_url"] = value.get("banner_url", "") if isinstance(value.get("banner_url", ""), str) else ""
    theme["menu_text"] = value.get("menu_text", "") if isinstance(value.get("menu_text", ""), str) else ""
    card_style = value.get("card_style")
    theme["card_style"] = card_style if card_style in ("rounded", "square") else THEMES[theme["preset"]]["card_style"]
    return theme
