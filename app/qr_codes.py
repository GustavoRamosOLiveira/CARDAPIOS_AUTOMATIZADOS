"""Helpers for restaurant menu QR codes and dependency-free printable PDFs."""

from __future__ import annotations

import re
from urllib.parse import quote, urlencode

import qrcode
from qrcode.constants import ERROR_CORRECT_H


MAX_TABLES_PER_PDF = 48
MAX_TABLE_LABEL_LENGTH = 32
_TABLE_LABEL = re.compile(r"[\w][\w .-]{0,31}\Z", re.UNICODE)


def normalize_table_label(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Informe um nome ou número de mesa válido.")
    value = value.strip()
    if (
        not value
        or len(value) > MAX_TABLE_LABEL_LENGTH
        or not _TABLE_LABEL.fullmatch(value)
        or value[-1] in " ."
    ):
        raise ValueError(
            f"Use até {MAX_TABLE_LABEL_LENGTH} letras, números, espaços, ponto, hífen ou sublinhado."
        )
    return value


def normalize_table_labels(values) -> list[str]:
    if not isinstance(values, (list, tuple)) or not values:
        raise ValueError("Informe ao menos uma mesa para gerar o PDF.")
    if len(values) > MAX_TABLES_PER_PDF:
        raise ValueError(f"Gere no máximo {MAX_TABLES_PER_PDF} mesas por PDF.")
    labels = [normalize_table_label(value) for value in values]
    if len({label.casefold() for label in labels}) != len(labels):
        raise ValueError("Cada mesa precisa ter uma identificação diferente.")
    return labels


def build_menu_qr_url(base_url: str, slug: str, table_label: str | None = None) -> str:
    url = f"{base_url.rstrip('/')}/{quote(slug, safe='')}"
    if table_label is not None:
        url += "?" + urlencode({"mesa": normalize_table_label(table_label)})
    return url


def make_qr_code(data: str, box_size: int = 20):
    code = qrcode.QRCode(
        version=None,
        error_correction=ERROR_CORRECT_H,
        box_size=box_size,
        border=4,
    )
    code.add_data(data)
    code.make(fit=True)
    return code


def render_qr_png(data: str, restaurant_name: str = "Cardápio digital", table_label: str | None = None) -> bytes:
    from io import BytesIO
    from textwrap import wrap

    from PIL import Image, ImageDraw, ImageFont

    qr_image = make_qr_code(data).make_image(
        fill_color="black", back_color="white",
    ).convert("RGB")
    width = max(1120, qr_image.width + 80)
    title_font = ImageFont.load_default(size=46)
    label_font = ImageFont.load_default(size=34)
    title_lines = wrap(restaurant_name, width=38) or ["Cardápio digital"]
    header_height = 24 + len(title_lines) * 54 + (50 if table_label else 0)
    canvas = Image.new("RGB", (width, header_height + qr_image.height + 40), "white")
    draw = ImageDraw.Draw(canvas)
    text_y = 18
    for title in title_lines:
        bounds = draw.textbbox((0, 0), title, font=title_font)
        draw.text(((width - (bounds[2] - bounds[0])) / 2, text_y), title, fill="black", font=title_font)
        text_y += 54
    if table_label:
        mesa_text = f"Mesa: {table_label}"
        bounds = draw.textbbox((0, 0), mesa_text, font=label_font)
        draw.text(((width - (bounds[2] - bounds[0])) / 2, text_y), mesa_text, fill="black", font=label_font)
    qr_x = (width - qr_image.width) // 2
    canvas.paste(qr_image, (qr_x, header_height))
    output = BytesIO()
    canvas.save(output, format="PNG", optimize=True)
    return output.getvalue()


def _pdf_text(value: str) -> bytes:
    encoded = str(value).encode("cp1252", errors="replace")
    encoded = encoded.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
    return b"(" + encoded + b")"


def _draw_text(commands: list[bytes], value: str, x: float, y: float, size: int, color="0 0 0"):
    commands.extend((
        f"{color} rg\n".encode("ascii"),
        f"BT /F1 {size} Tf {x:.2f} {y:.2f} Td ".encode("ascii"),
        _pdf_text(value), b" Tj ET\n",
    ))


def _pdf_page(labels, restaurant_name: str, base_url: str, slug: str) -> bytes:
    commands: list[bytes] = [b"1 1 1 rg 0 0 595 842 re f\n"]
    _draw_text(commands, "QR Codes do cardápio", 36, 808, 17, "0.08 0.25 0.18")
    _draw_text(commands, restaurant_name, 36, 790, 10, "0.25 0.30 0.27")
    lefts = (36.0, 309.5)
    tops = (766.0, 522.0, 278.0)
    card_width, card_height, qr_size = 249.5, 230.0, 172.0

    for index, label in enumerate(labels):
        column = index % 2
        row = index // 2
        left, top = lefts[column], tops[row]
        commands.extend((
            b"0.87 0.90 0.88 RG 0.7 w\n",
            f"{left:.2f} {top - card_height:.2f} {card_width:.2f} {card_height:.2f} re S\n".encode("ascii"),
        ))
        _draw_text(commands, restaurant_name[:38], left + 12, top - 19, 10, "0.08 0.25 0.18")
        _draw_text(commands, f"Mesa: {label}" if label else "Cardápio", left + 12, top - 35, 9)

        qr = make_qr_code(build_menu_qr_url(base_url, slug, label or None), box_size=1)
        matrix = qr.get_matrix()
        module = qr_size / len(matrix)
        x0 = left + (card_width - qr_size) / 2
        y0 = top - 35 - qr_size
        commands.append(b"0 0 0 rg\n")
        for matrix_row, values in enumerate(matrix):
            y = y0 + (len(matrix) - 1 - matrix_row) * module
            for matrix_col, dark in enumerate(values):
                if dark:
                    x = x0 + matrix_col * module
                    commands.append(
                        f"{x:.2f} {y:.2f} {module + 0.03:.2f} {module + 0.03:.2f} re f\n".encode("ascii")
                    )

    return b"".join(commands)


def render_qr_pdf(codes, restaurant_name: str, base_url: str, slug: str) -> bytes:
    """Render (table label, QR URL) entries into an A4 sheet of vector QR codes."""
    if not codes or len(codes) > MAX_TABLES_PER_PDF:
        raise ValueError("A quantidade de QR Codes para impressão é inválida.")
    pages = []
    for start in range(0, len(codes), 6):
        page_codes = codes[start:start + 6]
        pages.append(_pdf_page(
            [label for label, _url in page_codes], restaurant_name, base_url, slug,
        ))

    objects: list[bytes] = [b"", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"]
    page_ids = []
    for content in pages:
        page_id = len(objects) + 1
        content_id = page_id + 1
        page_ids.append(page_id)
        objects.extend((
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
            ).encode("ascii"),
            f"<< /Length {len(content)} >>\nstream\n".encode("ascii") + content + b"endstream",
        ))
    kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

    pdf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for object_id, body in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{object_id} 0 obj\n".encode("ascii"))
        pdf.extend(body)
        pdf.extend(b"\nendobj\n")
    xref_offset = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return bytes(pdf)
