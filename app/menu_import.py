import os
import re
import tempfile
import uuid
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

import pytesseract
from flask import current_app
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.utils import secure_filename

from .menu_html import MenuHtmlError, normalize_menu_value, parse_menu_html
from .models import MAX_PRODUCT_NAME_LENGTH

MAX_MENU_IMAGES = 5
MAX_MENU_IMAGE_BYTES = 2 * 1024 * 1024
MAX_MENU_UPLOAD_BYTES = MAX_MENU_IMAGES * MAX_MENU_IMAGE_BYTES
MAX_MENU_PRODUCTS = 100
MAX_IMAGE_PIXELS = 25_000_000
MAX_PRODUCT_PRICE_CENTS = 2_147_483_647
IMAGE_EXTENSIONS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP",
}
HTML_EXTENSIONS = {".html", ".htm"}

_PRICE_AT_END = re.compile(
    r"(?P<currency>R\$\s*)?(?P<amount>(?:\d{1,3}(?:\.\d{3})+|\d+)(?:[,.]\d{2})?)\s*$",
    re.IGNORECASE,
)
_BULLET_PREFIX = re.compile(r"^\s*[•●▪*-]\s*")
_IGNORED_HEADINGS = {
    "cardapio", "menu", "nossos produtos", "promocao", "promocoes",
    "pedido", "pedidos", "delivery", "telefone", "horario de funcionamento",
}


class MenuImageError(ValueError):
    pass


class MenuOcrUnavailableError(RuntimeError):
    pass


def _normalized(value):
    return normalize_menu_value(value)


def _price_value(match):
    raw_amount = match.group("amount")
    has_currency = bool(match.group("currency"))
    if not has_currency:
        separator = "," if "," in raw_amount else "."
        if separator not in raw_amount or len(raw_amount.rsplit(separator, 1)[1]) != 2:
            return None
    if "," in raw_amount:
        normalized = raw_amount.replace(".", "").replace(",", ".")
    elif "." in raw_amount:
        groups = raw_amount.split(".")
        if has_currency and len(groups[-1]) == 3:
            normalized = "".join(groups)
        else:
            whole, fraction = raw_amount.rsplit(".", 1)
            normalized = whole.replace(".", "") + ("." + fraction if len(fraction) == 2 else "")
    else:
        normalized = raw_amount
    try:
        amount = Decimal(normalized)
        cents = int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite() or cents <= 0 or cents > MAX_PRODUCT_PRICE_CENTS:
        return None
    return f"{Decimal(cents) / 100:.2f}"


def _clean_product_name(value):
    value = _BULLET_PREFIX.sub("", value)
    return value.strip(" \t.-–—|:;·•*")


def _is_product_name(value):
    if not value:
        return False
    if _normalized(value) in _IGNORED_HEADINGS:
        return False
    return re.search(r"[^\W\d_]", value, flags=re.UNICODE) is not None


def parse_menu_text(text, categories):
    category_names = {_normalized(category.name): category.name for category in categories}
    products = []
    seen = set()
    current_category_name = ""
    pending = None

    def add_product(candidate):
        nonlocal pending
        if not candidate:
            return
        key = (
            _normalized(candidate["name"]),
            _normalized(candidate["variation"]),
            candidate["price"],
            _normalized(candidate["category_name"]),
        )
        if key not in seen:
            seen.add(key)
            products.append(candidate)
            if len(products) > MAX_MENU_PRODUCTS:
                raise MenuImageError(
                    f"Foram encontrados mais de {MAX_MENU_PRODUCTS} itens. Envie menos imagens por vez."
                )
        pending = None

    for raw_line in text.splitlines():
        line = raw_line.strip().rstrip(".… ")
        if not line:
            continue

        matched_category_name = category_names.get(_normalized(line))
        if matched_category_name is not None:
            add_product(pending)
            current_category_name = matched_category_name
            continue

        match = _PRICE_AT_END.search(line)
        price = _price_value(match) if match else None
        if price is not None:
            name = _clean_product_name(line[:match.start()])
            if name:
                add_product(pending)
                add_product({
                    "name": name,
                    "variation": "",
                    "price": price,
                    "category_name": current_category_name,
                })
            elif pending:
                pending["price"] = price
                add_product(pending)
            continue

        name = _clean_product_name(line)
        if _is_product_name(name):
            add_product(pending)
            pending = {
                "name": name,
                "variation": "",
                "price": "",
                "category_name": current_category_name,
            }

    add_product(pending)
    return products


def _read_image(path, filename, expected_format):
    try:
        with Image.open(path) as image:
            if image.format != expected_format:
                raise MenuImageError(
                    f"{filename}: a extensão não corresponde ao formato real da imagem."
                )
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise MenuImageError(
                    f"{filename}: a imagem excede o limite de resolução permitido."
                )
            image.verify()
        with Image.open(path) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise MenuImageError(
                    f"{filename}: a imagem excede o limite de resolução permitido."
                )
            image = ImageOps.exif_transpose(image).convert("L")
            image.thumbnail((3000, 3000))
            return image
    except MenuImageError:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError) as error:
        raise MenuImageError(
            f"{filename}: não foi possível abrir uma imagem válida."
        ) from error


def _read_ocr(image):
    reader = current_app.config.get("MENU_OCR_READER")
    if reader is not None:
        text = reader(image)
        if not isinstance(text, str):
            raise MenuOcrUnavailableError("O serviço de OCR configurado retornou um resultado inválido.")
        return text

    if current_app.config.get("VERCEL"):
        raise MenuOcrUnavailableError(
            "OCR por foto indisponível neste ambiente: a Vercel não garante o "
            "executável Tesseract nem o idioma português. Use a importação HTML "
            "ou configure um adaptador OCR validado."
        )

    tesseract_cmd = os.getenv("TESSERACT_CMD", "").strip()
    pytesseract.pytesseract.tesseract_cmd = tesseract_cmd or "tesseract"
    try:
        return pytesseract.image_to_string(image, lang="por")
    except (pytesseract.TesseractNotFoundError, pytesseract.TesseractError) as error:
        raise MenuOcrUnavailableError(
            "Não foi possível executar o Tesseract ou carregar o idioma português. "
            "Instale o Tesseract com os dados de idioma por e configure TESSERACT_CMD, se necessário."
        ) from error


def extract_menu_products(uploads, categories):
    found = []
    seen = set()
    filenames = []
    warnings = []
    category_names = set()

    with tempfile.TemporaryDirectory(prefix="cardapio-ocr-") as temporary_directory:
        for upload in uploads:
            filename = secure_filename(upload.filename or "")[:120] or "imagem"
            filenames.append(filename)
            extension = Path(filename).suffix.lower()
            if extension not in IMAGE_EXTENSIONS and extension not in HTML_EXTENSIONS:
                raise MenuImageError(
                    f"{filename}: use JPG, JPEG, PNG, WebP, HTML ou HTM."
                )
            content = upload.stream.read(MAX_MENU_IMAGE_BYTES + 1)
            if len(content) > MAX_MENU_IMAGE_BYTES:
                raise MenuImageError(
                    f"{filename}: cada arquivo deve ter no máximo 2 MB."
                )

            if extension in HTML_EXTENSIONS:
                try:
                    products, found_category_count = parse_menu_html(content)
                except MenuHtmlError as error:
                    raise MenuImageError(f"{filename}: {error}") from error
                category_names.update(
                    _normalized(product["category_name"])
                    for product in products if product["category_name"]
                )
                if found_category_count == 0:
                    warnings.append(f"{filename}: não foram encontrados produtos.")
            else:
                image_path = Path(temporary_directory) / uuid.uuid4().hex
                image_path.write_bytes(content)
                image = _read_image(image_path, filename, IMAGE_EXTENSIONS[extension])
                text = _read_ocr(image)
                if not text.strip():
                    warnings.append(f"{filename}: o OCR não encontrou texto legível.")
                    continue
                products = parse_menu_text(text, categories)
                category_names.update(
                    _normalized(product["category_name"])
                    for product in products if product["category_name"]
                )

            for product in products:
                key = (
                    _normalized(product["name"]),
                    _normalized(product["variation"]),
                    product["price"],
                    _normalized(product["category_name"]),
                )
                product_name = product["name"]
                variation = product["variation"]
                category_name = product["category_name"]
                is_complete = (
                    bool(product_name)
                    and len(product_name) <= MAX_PRODUCT_NAME_LENGTH
                    and len(variation) <= 40
                    and bool(category_name)
                    and len(category_name) <= 80
                    and len(
                        f"{product_name} ({variation})" if variation else product_name
                    ) <= MAX_PRODUCT_NAME_LENGTH
                    and parse_product_price(product["price"]) is not None
                )
                if is_complete and key in seen:
                    continue
                if is_complete:
                    seen.add(key)
                found.append(product)
                if len(found) > MAX_MENU_PRODUCTS:
                    raise MenuImageError(
                        f"Foram encontrados mais de {MAX_MENU_PRODUCTS} itens. "
                        "Envie menos imagens por vez."
                    )

    return found, filenames, warnings, len(category_names)


def parse_product_price(value):
    try:
        amount = Decimal(value.strip().replace(",", "."))
        if not amount.is_finite() or amount <= 0:
            return None
        cents = int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return cents if cents <= MAX_PRODUCT_PRICE_CENTS else None
