import re
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from html.parser import HTMLParser

import json5

MAX_PRODUCT_PRICE_CENTS = 2_147_483_647
MAX_HTML_PRODUCTS = 100
_DATA_DECLARATION = re.compile(r"\b(?:const|let|var)\s+DATA\s*=")
_PRICE_KEYS = ("price", "p", "value", "amount", "preco", "valor")
_LABEL_KEYS = ("label", "size", "tamanho", "option", "variation", "title", "name", "d")
_CONTAINER_KEYS = ("options", "variations", "sizes", "items", "values", "opcoes")
_METADATA_KEYS = {"c", "code", "id", "sku", "currency", "discount", "oldprice"}


class MenuHtmlError(ValueError):
    pass


def normalize_menu_value(value):
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", normalized.casefold()).strip()


class _ScriptCollector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.scripts = []
        self._inside_script = False
        self._script_parts = []

    def handle_starttag(self, tag, _attrs):
        if tag.lower() == "script":
            self._inside_script = True
            self._script_parts = []

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self._inside_script:
            self.scripts.append("".join(self._script_parts))
            self._inside_script = False
            self._script_parts = []

    def handle_data(self, data):
        if self._inside_script:
            self._script_parts.append(data)

    def finish(self):
        if self._inside_script:
            self.scripts.append("".join(self._script_parts))


class _TextCollector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _plain_text(value):
    parser = _TextCollector()
    parser.feed(value)
    parser.close()
    return " ".join("".join(parser.parts).split())


def _mask_javascript_strings_and_comments(source):
    masked = list(source)
    index = 0
    while index < len(source):
        if source[index] in ("'", '"', "`"):
            quote = source[index]
            masked[index] = " "
            index += 1
            while index < len(source):
                if source[index] == "\\":
                    masked[index] = " "
                    if index + 1 < len(source):
                        if source[index + 1] not in "\r\n":
                            masked[index + 1] = " "
                        index += 2
                        continue
                char = source[index]
                if char not in "\r\n":
                    masked[index] = " "
                index += 1
                if char == quote:
                    break
            continue
        if source.startswith("//", index):
            while index < len(source) and source[index] not in "\r\n":
                masked[index] = " "
                index += 1
            continue
        if source.startswith("/*", index):
            masked[index] = masked[index + 1] = " "
            index += 2
            while index < len(source) and not source.startswith("*/", index):
                if source[index] not in "\r\n":
                    masked[index] = " "
                index += 1
            if index < len(source):
                masked[index] = masked[index + 1] = " "
                index += 2
            continue
        index += 1
    return "".join(masked)


def _skip_space_and_comments(source, index):
    while index < len(source):
        if source[index].isspace():
            index += 1
        elif source.startswith("//", index):
            newline = source.find("\n", index + 2)
            index = len(source) if newline == -1 else newline + 1
        elif source.startswith("/*", index):
            close = source.find("*/", index + 2)
            if close == -1:
                raise MenuHtmlError("O HTML contém um comentário JavaScript incompleto.")
            index = close + 2
        else:
            return index
    return index


def _extract_balanced_literal(source, index):
    index = _skip_space_and_comments(source, index)
    if index >= len(source) or source[index] not in "[{":
        raise MenuHtmlError("A variável DATA não contém uma estrutura literal compatível.")
    start = index
    closing = []
    quote = None

    while index < len(source):
        char = source[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if char in ("'", '"'):
            quote = char
        elif source.startswith("//", index):
            newline = source.find("\n", index + 2)
            index = len(source) if newline == -1 else newline + 1
            continue
        elif source.startswith("/*", index):
            close = source.find("*/", index + 2)
            if close == -1:
                raise MenuHtmlError("O HTML contém um comentário JavaScript incompleto.")
            index = close + 2
            continue
        elif char == "{":
            closing.append("}")
        elif char == "[":
            closing.append("]")
        elif char in "}]":
            if not closing or char != closing.pop():
                raise MenuHtmlError("A estrutura DATA está malformada.")
            if not closing:
                return source[start:index + 1]
        index += 1
    raise MenuHtmlError("A estrutura DATA está incompleta.")


def _load_menu_data(scripts):
    for script in scripts:
        masked = _mask_javascript_strings_and_comments(script)
        for match in _DATA_DECLARATION.finditer(masked):
            try:
                literal = _extract_balanced_literal(script, match.end())
                data = json5.loads(literal)
            except (MenuHtmlError, ValueError, TypeError, RecursionError):
                continue
            if isinstance(data, list):
                return data
            if isinstance(data, dict) and isinstance(data.get("categories"), list):
                return data["categories"]
    raise MenuHtmlError(
        "Não foi possível identificar produtos. O HTML precisa conter uma variável "
        "DATA com categorias e itens em formato compatível."
    )


def _parse_price_cents(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        raw = str(value)
    elif isinstance(value, str):
        raw = re.sub(r"(?i)^r\$\s*", "", value.strip()).replace(" ", "")
    else:
        return None
    if not raw or not re.fullmatch(r"\d+(?:[,.]\d{1,2})?|\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", raw):
        return None
    if "," in raw:
        normalized = raw.replace(".", "").replace(",", ".")
    elif raw.count(".") > 1:
        groups = raw.split(".")
        if any(len(group) != 3 for group in groups[1:]):
            return None
        normalized = "".join(groups)
    elif "." in raw and len(raw.rsplit(".", 1)[1]) == 3:
        normalized = raw.replace(".", "")
    else:
        normalized = raw
    try:
        amount = Decimal(normalized)
        cents = int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite() or cents <= 0 or cents > MAX_PRODUCT_PRICE_CENTS:
        return None
    return cents


def _price_options(value, inherited_label="", depth=0):
    if depth > 8:
        return []
    cents = _parse_price_cents(value)
    if cents is not None:
        return [(inherited_label, cents)]

    options = []
    if isinstance(value, list):
        for index, item in enumerate(value):
            fallback = f"Opção {index + 1}" if len(value) > 1 else inherited_label
            options.extend(_price_options(item, fallback, depth + 1))
        return options
    if not isinstance(value, dict):
        return []

    entries = {str(key).casefold().replace("-", "_"): child for key, child in value.items()}
    label = inherited_label
    for key in _LABEL_KEYS:
        label_value = entries.get(key)
        if isinstance(label_value, (str, int)) and not isinstance(label_value, bool):
            label = str(label_value).strip() or label
            break

    for key in _PRICE_KEYS:
        price_value = entries.get(key)
        cents = _parse_price_cents(price_value)
        if cents is not None:
            return [(label, cents)]
        if isinstance(price_value, (dict, list)):
            options.extend(_price_options(price_value, label, depth + 1))
    if options:
        return options
    for key in _CONTAINER_KEYS:
        if key in entries:
            options.extend(_price_options(entries[key], label, depth + 1))
    if options:
        return options

    excluded = set(_PRICE_KEYS) | set(_LABEL_KEYS) | set(_CONTAINER_KEYS) | _METADATA_KEYS
    for key, child in value.items():
        if str(key).casefold() not in excluded:
            options.extend(_price_options(child, str(key).strip(), depth + 1))
    return options


def parse_menu_html(content):
    try:
        try:
            document = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            document = content.decode("cp1252")
        parser = _ScriptCollector()
        parser.feed(document)
        parser.close()
        parser.finish()
        categories = _load_menu_data(parser.scripts)
    except MenuHtmlError:
        raise
    except (ValueError, UnicodeError, RecursionError) as error:
        raise MenuHtmlError(
            "Não foi possível interpretar o HTML enviado. Verifique se o arquivo está íntegro."
        ) from error

    products = []
    seen = set()
    category_names = set()
    for category in categories:
        if not isinstance(category, dict):
            continue
        raw_category_name = category.get("name")
        category_name = (
            _plain_text(raw_category_name).strip()
            if isinstance(raw_category_name, str) else ""
        )
        items = category.get("items")
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_name = item.get("d", item.get("name"))
            if (
                (not isinstance(raw_name, str) or not raw_name.strip())
                and isinstance(item.get("name"), str)
            ):
                raw_name = item["name"]
            name = _plain_text(raw_name).strip() if isinstance(raw_name, str) else ""

            raw_price = item.get("p")
            options = _price_options(raw_price)
            if not options:
                invalid_price = (
                    str(raw_price).strip()
                    if isinstance(raw_price, (str, int, float)) and not isinstance(raw_price, bool)
                    else ""
                )
                options = [("", None, invalid_price)]
            else:
                options = [
                    (variation, cents, f"{Decimal(cents) / 100:.2f}")
                    for variation, cents in options
                ]
            code = item.get("c")
            code_key = str(code).strip() if code is not None and not isinstance(code, bool) else ""
            for variation, cents, price in options:
                variation = _plain_text(str(variation)).strip()
                key = (
                    "code", normalize_menu_value(code_key), normalize_menu_value(variation),
                    normalize_menu_value(category_name),
                ) if code_key else (
                    "name", normalize_menu_value(name), normalize_menu_value(variation),
                    price, normalize_menu_value(category_name),
                )
                if name and category_name and cents is not None and key in seen:
                    continue
                if name and category_name and cents is not None:
                    seen.add(key)
                products.append({
                    "name": name,
                    "variation": variation,
                    "price": price,
                    "category_name": category_name,
                })
                if category_name:
                    category_names.add(normalize_menu_value(category_name))
                if len(products) > MAX_HTML_PRODUCTS:
                    raise MenuHtmlError(
                        f"Foram encontrados mais de {MAX_HTML_PRODUCTS} itens. Envie um HTML menor."
                    )
    return products, len(category_names)
