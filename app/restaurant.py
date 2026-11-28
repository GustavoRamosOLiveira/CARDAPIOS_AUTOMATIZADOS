import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from .extensions import db
from .models import Category, Coupon, Order, Product, ProductAddon
from .permissions import can_access_menu, has_feature, is_trial_active, require_feature, require_restaurant
from .themes import COLOR_FIELDS, THEMES, build_theme, normalize_theme

bp = Blueprint("restaurant", __name__)
MAX_CENTS = 2_147_483_647
ORDER_STATUSES = ("Aguardando confirmação", "Em preparação", "Pronto", "Saiu para entrega", "Concluído", "Cancelado")


def _cents(field):
    try:
        amount = Decimal(request.form.get(field, "").replace(",", "."))
        if not amount.is_finite() or amount < 0:
            return None
        cents = int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return cents if cents <= MAX_CENTS else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _validate_image_url(value):
    value = value.strip()[:500]
    if not value:
        return ""
    parsed = urlparse(value)
    if not ((parsed.scheme == "https" and parsed.netloc) or (not parsed.scheme and value.startswith("/") and not value.startswith("//"))):
        abort(400, description="Use uma URL HTTPS ou caminho local para a imagem.")
    return value


@bp.get("/")
@require_restaurant
def dashboard():
    restaurant = current_user.restaurant
    counts = {
        "products": Product.query.filter_by(restaurant_id=restaurant.id).count(),
        "categories": Category.query.filter_by(restaurant_id=restaurant.id).count(),
        "orders": restaurant.orders,
    }
    active_orders = Order.query.filter(
        Order.restaurant_id == restaurant.id,
        Order.status != "Concluído",
    ).order_by(Order.created_at.desc()).limit(100).all()
    completed_orders = Order.query.filter_by(
        restaurant_id=restaurant.id, status="Concluído",
    ).order_by(Order.created_at.desc()).all()
    return render_template("restaurant.html", restaurant=restaurant, counts=counts,
                           active_orders=active_orders, completed_orders=completed_orders,
                           order_statuses=ORDER_STATUSES,
                           categories=Category.query.filter_by(restaurant_id=restaurant.id).all(),
                           products=Product.query.filter_by(restaurant_id=restaurant.id).all(),
                           theme=normalize_theme(json.loads(restaurant.theme_json or "{}")),
                           themes=THEMES,
                           trial_active=is_trial_active(restaurant),
                           menu_access=can_access_menu(restaurant))


@bp.post("/pedidos/<int:order_id>/status")
@require_restaurant
def update_order_status(order_id):
    order = Order.query.filter_by(
        id=order_id, restaurant_id=current_user.restaurant_id,
    ).first_or_404()
    status = request.form.get("status", "")
    if status not in ORDER_STATUSES:
        abort(400, description="Status de pedido inválido.")
    order.status = status
    db.session.commit()
    flash(f"Status do pedido #{order.id} atualizado.", "success")
    return redirect(url_for("restaurant.dashboard") + "#pedidos")


@bp.post("/perfil")
@require_restaurant
def update_profile():
    restaurant = current_user.restaurant
    name = request.form.get("name", "").strip()
    phone = re.sub(r"\D", "", request.form.get("phone", ""))
    if not name or len(phone) < 10:
        flash("Informe o nome e um WhatsApp com DDD.", "error")
        return redirect(url_for("restaurant.dashboard"))
    restaurant.name = name
    restaurant.phone = phone
    restaurant.description = request.form.get("description", "").strip()[:500]
    restaurant.address = request.form.get("address", "").strip()[:250]
    restaurant.opening_hours = request.form.get("opening_hours", "").strip()[:500]
    if has_feature(restaurant, "delivery"):
        fee = _cents("delivery_fee")
        if fee is None:
            flash("Taxa de entrega inválida.", "error")
            return redirect(url_for("restaurant.dashboard"))
        restaurant.delivery_fee_cents = fee
    db.session.commit()
    flash("Informações atualizadas.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/categorias")
@require_restaurant
def create_category():
    restaurant = current_user.restaurant
    name = request.form.get("name", "").strip()
    limit = restaurant.plan.category_limit
    count = Category.query.filter_by(restaurant_id=restaurant.id).count()
    if not name or len(name) > 80:
        abort(400)
    if limit is not None and count >= limit:
        abort(403, description="O limite de categorias do plano foi atingido.")
    if Category.query.filter_by(restaurant_id=restaurant.id, name=name).first():
        flash("Já existe uma categoria com esse nome.", "error")
        return redirect(url_for("restaurant.dashboard"))
    db.session.add(Category(restaurant_id=restaurant.id, name=name))
    db.session.commit()
    flash("Categoria criada.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/categorias/<int:category_id>/excluir")
@require_restaurant
def delete_category(category_id):
    category = db.get_or_404(Category, category_id)
    if category.restaurant_id != current_user.restaurant_id:
        abort(404)
    if category.products:
        flash("Remova ou mova os produtos antes de excluir a categoria.", "error")
        return redirect(url_for("restaurant.dashboard"))
    db.session.delete(category)
    db.session.commit()
    flash("Categoria excluída.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/categorias/<int:category_id>")
@require_restaurant
def update_category(category_id):
    category = db.get_or_404(Category, category_id)
    if category.restaurant_id != current_user.restaurant_id:
        abort(404)
    name = request.form.get("name", "").strip()
    if not name or len(name) > 80:
        abort(400)
    category.name = name
    db.session.commit()
    flash("Categoria atualizada.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/produtos")
@require_restaurant
def create_product():
    restaurant = current_user.restaurant
    limit = restaurant.plan.product_limit
    count = Product.query.filter_by(restaurant_id=restaurant.id).count()
    category = db.session.get(Category, request.form.get("category_id", type=int))
    price = _cents("price")
    if not category or category.restaurant_id != restaurant.id or price is None or price <= 0:
        abort(400)
    if limit is not None and count >= limit:
        abort(403, description="O limite de produtos do plano foi atingido.")
    name = request.form.get("name", "").strip()
    if not name or len(name) > 120:
        abort(400)
    product = Product(
        restaurant_id=restaurant.id, category_id=category.id, name=name,
        description=request.form.get("description", "").strip()[:500],
        price_cents=price, image_url=_validate_image_url(request.form.get("image_url", "")),
    )
    db.session.add(product)
    db.session.commit()
    flash("Produto criado.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/produtos/<int:product_id>/excluir")
@require_restaurant
def delete_product(product_id):
    product = db.get_or_404(Product, product_id)
    if product.restaurant_id != current_user.restaurant_id:
        abort(404)
    db.session.delete(product)
    db.session.commit()
    flash("Produto excluído.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/produtos/<int:product_id>")
@require_restaurant
def update_product(product_id):
    product = db.get_or_404(Product, product_id)
    if product.restaurant_id != current_user.restaurant_id:
        abort(404)
    category = db.session.get(Category, request.form.get("category_id", type=int))
    price = _cents("price")
    name = request.form.get("name", "").strip()
    if not category or category.restaurant_id != current_user.restaurant_id or not name or price is None or price <= 0:
        abort(400)
    product.name = name[:120]
    product.description = request.form.get("description", "").strip()[:500]
    product.price_cents = price
    product.category_id = category.id
    product.image_url = _validate_image_url(request.form.get("image_url", ""))
    product.is_active = request.form.get("is_active") == "yes"
    if has_feature(current_user.restaurant, "featured_products"):
        product.is_featured = request.form.get("is_featured") == "yes"
    if has_feature(current_user.restaurant, "availability_schedule"):
        product.available_from = _datetime_field("available_from")
        product.available_until = _datetime_field("available_until")
        if product.available_from and product.available_until and product.available_until <= product.available_from:
            abort(400)
    elif product.is_featured or product.available_from or product.available_until:
        product.is_featured = False
        product.available_from = None
        product.available_until = None
    db.session.commit()
    flash("Produto atualizado.", "success")
    return redirect(url_for("restaurant.dashboard"))


def _datetime_field(name):
    value = request.form.get(name, "").strip()
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            abort(400)
        local_value = parsed.replace(tzinfo=ZoneInfo("America/Sao_Paulo"))
        return local_value.astimezone(timezone.utc)
    except ValueError:
        abort(400)


@bp.post("/produtos/<int:product_id>/adicionais")
@require_feature("addons")
def create_addon(product_id):
    product = db.get_or_404(Product, product_id)
    if product.restaurant_id != current_user.restaurant_id:
        abort(404)
    name = request.form.get("name", "").strip()
    price = _cents("price")
    if not name or price is None:
        abort(400)
    db.session.add(ProductAddon(product_id=product.id, name=name, price_cents=price))
    db.session.commit()
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/adicionais/<int:addon_id>/excluir")
@require_feature("addons")
def delete_addon(addon_id):
    addon = db.get_or_404(ProductAddon, addon_id)
    if addon.product.restaurant_id != current_user.restaurant_id:
        abort(404)
    db.session.delete(addon)
    db.session.commit()
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/personalizacao")
@require_restaurant
def update_customization():
    restaurant = current_user.restaurant
    if not has_feature(restaurant, "custom_colors"):
        abort(403, description="Cores personalizadas estão disponíveis no plano Profissional.")
    preset = request.form.get("preset", "modern-light")
    mode = request.form.get("mode", "light")
    if preset not in THEMES or mode not in ("light", "dark"):
        abort(400, description="Selecione um tema e modo válidos.")
    colors = build_theme(preset, mode)
    for field in COLOR_FIELDS:
        value = request.form.get(field, "")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
            abort(400)
        colors[field] = value
    colors["preset"] = preset
    colors["mode"] = mode
    colors["logo_url"] = _validate_image_url(request.form.get("logo_url", ""))
    if has_feature(restaurant, "advanced_customization"):
        colors["banner_url"] = _validate_image_url(request.form.get("banner_url", ""))
        colors["menu_text"] = request.form.get("menu_text", "").strip()[:160]
        colors["card_style"] = request.form.get("card_style", "rounded")
        if colors["card_style"] not in ("rounded", "square"):
            abort(400)
    else:
        existing = normalize_theme(json.loads(restaurant.theme_json or "{}"))
        for field in ("banner_url", "menu_text"):
            if field in existing:
                colors[field] = existing[field]
        colors["card_style"] = THEMES[preset]["card_style"]
    restaurant.theme_json = json.dumps(colors)
    db.session.commit()
    flash("Aparência do cardápio salva.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/personalizacao/paleta")
@require_restaurant
def update_preset():
    restaurant = current_user.restaurant
    if not has_feature(restaurant, "preset_themes"):
        abort(403)
    key = request.form.get("preset")
    mode = request.form.get("mode")
    if key not in THEMES or (mode is not None and mode not in ("light", "dark")):
        abort(400)
    current = normalize_theme(json.loads(restaurant.theme_json or "{}"))
    theme = build_theme(key, mode)
    theme["logo_url"] = current["logo_url"]
    if has_feature(restaurant, "advanced_customization"):
        theme["banner_url"] = current["banner_url"]
        theme["menu_text"] = current["menu_text"]
    restaurant.theme_json = json.dumps(theme)
    db.session.commit()
    flash("Tema aplicado ao cardápio.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/personalizacao/restaurar")
@require_restaurant
def restore_customization():
    if not has_feature(current_user.restaurant, "preset_themes"):
        abort(403)
    current_user.restaurant.theme_json = json.dumps(build_theme())
    db.session.commit()
    flash("Tema original restaurado.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/cupons")
@require_feature("coupons")
def create_coupon():
    restaurant = current_user.restaurant
    code = request.form.get("code", "").strip().upper()
    try:
        discount = int(request.form.get("discount_percent", ""))
    except ValueError:
        abort(400)
    if not re.fullmatch(r"[A-Z0-9_-]{3,40}", code) or not 1 <= discount <= 90:
        abort(400)
    if Coupon.query.filter_by(restaurant_id=restaurant.id, code=code).first():
        flash("Esse cupom já existe.", "error")
        return redirect(url_for("restaurant.dashboard"))
    coupon = Coupon(restaurant_id=restaurant.id, code=code, discount_percent=discount)
    coupon.expires_at = _datetime_field("expires_at")
    db.session.add(coupon)
    db.session.commit()
    flash("Cupom criado.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/cupons/<int:coupon_id>/excluir")
@require_feature("coupons")
def delete_coupon(coupon_id):
    coupon = db.get_or_404(Coupon, coupon_id)
    if coupon.restaurant_id != current_user.restaurant_id:
        abort(404)
    db.session.delete(coupon)
    db.session.commit()
    return redirect(url_for("restaurant.dashboard"))


@bp.get("/qrcode.png")
@require_feature("qr_code")
def qr_code():
    import io
    import qrcode
    from flask import send_file

    url = f"{current_app.config['APP_BASE_URL']}/{current_user.restaurant.slug}"
    image = qrcode.make(url)
    output = io.BytesIO()
    image.save(output, format="PNG")
    output.seek(0)
    return send_file(output, mimetype="image/png", download_name="cardapio-qr.png")


@bp.get("/relatorios")
@require_feature("basic_reports")
def reports():
    restaurant = current_user.restaurant
    orders = sorted(restaurant.orders, key=lambda order: order.created_at, reverse=True)
    total = sum(order.total_cents for order in orders)
    popular = {}
    if has_feature(restaurant, "advanced_reports"):
        for order in orders:
            for item in json.loads(order.items_json):
                popular[item["product"]] = popular.get(item["product"], 0) + item["quantity"]
    return render_template("reports.html", orders=orders, total=total,
                           advanced=has_feature(restaurant, "advanced_reports"),
                           popular=sorted(popular.items(), key=lambda item: item[1], reverse=True)[:10])
