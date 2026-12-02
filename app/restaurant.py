import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import urlparse
from zoneinfo import ZoneInfo
from sqlalchemy.exc import IntegrityError

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from .extensions import db
from .models import (
    MAX_PRODUCT_NAME_LENGTH,
    AuditLog,
    Category,
    Coupon,
    DeliveryRate,
    Order,
    Product,
    ProductAddon,
)
from .delivery import normalize_delivery_city, normalize_delivery_state
from .menu_import import (
    MAX_MENU_IMAGES,
    MAX_MENU_PRODUCTS,
    MenuImageError,
    MenuOcrUnavailableError,
    extract_menu_products,
    normalize_menu_value,
    parse_product_price,
)
from .permissions import can_access_menu, has_feature, is_trial_active, require_feature, require_restaurant
from .themes import COLOR_FIELDS, THEMES, build_theme, normalize_theme

bp = Blueprint("restaurant", __name__)
MAX_CENTS = 2_147_483_647
ORDER_STATUSES = ("Aguardando confirmação", "Em preparação", "Pronto", "Saiu para entrega", "Concluído", "Cancelado")
PAGE_SIZE = 25


def _cents(field):
    try:
        amount = Decimal(request.form.get(field, "").replace(",", "."))
        if not amount.is_finite() or amount < 0:
            return None
        cents = int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return cents if cents <= MAX_CENTS else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _audit(action, target_type, target_id, details=None):
    db.session.add(AuditLog(
        actor_id=current_user.id,
        restaurant_id=current_user.restaurant_id,
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        details_json=json.dumps(details or {}, ensure_ascii=False),
    ))


def _validate_image_url(value):
    value = value.strip()[:500]
    if not value:
        return ""
    parsed = urlparse(value)
    if not ((parsed.scheme == "https" and parsed.netloc) or (not parsed.scheme and value.startswith("/") and not value.startswith("//"))):
        abort(400, description="Use uma URL HTTPS ou caminho local para a imagem.")
    return value


def _annotate_menu_import_products(products):
    annotated = []
    for product in products:
        row = {
            "name": str(product.get("name") or "").strip(),
            "variation": str(product.get("variation") or "").strip(),
            "price": str(product.get("price") or "").strip(),
            "category_name": str(product.get("category_name") or "").strip(),
        }
        errors = {}
        if not row["name"]:
            errors["name"] = "Informe o nome do produto."
        elif len(row["name"]) > MAX_PRODUCT_NAME_LENGTH:
            errors["name"] = "Este nome é muito longo. Revise o texto para continuar."
        elif row["variation"] and len(
            f'{row["name"]} ({row["variation"]})'
        ) > MAX_PRODUCT_NAME_LENGTH:
            errors["name"] = "O nome com a variação pode ter no máximo 255 caracteres."
        if len(row["variation"]) > 40:
            errors["variation"] = "A variação pode ter no máximo 40 caracteres."
        if not row["price"]:
            errors["price"] = "Informe o preço deste produto."
        elif parse_product_price(row["price"]) is None:
            errors["price"] = "Informe um preço válido maior que zero."
        if not row["category_name"]:
            errors["category_name"] = "Informe a categoria deste produto."
        elif len(row["category_name"]) > 80:
            errors["category_name"] = "A categoria pode ter no máximo 80 caracteres."

        if not row["name"]:
            row["status"] = "Nome vazio"
        elif len(row["name"]) > MAX_PRODUCT_NAME_LENGTH or (
            "name" in errors and row["variation"]
        ):
            row["status"] = "Nome muito longo"
        elif not row["price"]:
            row["status"] = "Preço ausente"
        elif parse_product_price(row["price"]) is None:
            row["status"] = "Preço inválido"
        elif errors:
            row["status"] = "Dados incompletos"
        else:
            row["status"] = "Válido"
        row["errors"] = errors
        annotated.append(row)
    return annotated


def _render_menu_import_review(products, error, status=400):
    products = _annotate_menu_import_products(products)
    categories = Category.query.filter_by(
        restaurant_id=current_user.restaurant_id,
    ).order_by(Category.name).all()
    category_count = len({
        normalize_menu_value(product["category_name"])
        for product in products if product["category_name"]
    })
    return render_template(
        "menu_import.html",
        categories=categories,
        files=[],
        products=products,
        warnings=[],
        category_count=category_count,
        error=error,
    ), status


@bp.get("/")
@require_restaurant
def dashboard():
    restaurant = current_user.restaurant
    counts = {
        "products": Product.query.filter_by(restaurant_id=restaurant.id, is_active=True).count(),
        "categories": Category.query.filter_by(restaurant_id=restaurant.id, is_active=True).count(),
        "orders": Order.query.filter_by(restaurant_id=restaurant.id).count(),
    }
    active_orders = Order.query.filter(
        Order.restaurant_id == restaurant.id,
        Order.status != "Concluído",
    ).order_by(Order.created_at.desc(), Order.id.desc()).paginate(
        page=request.args.get("active_page", 1, type=int), per_page=PAGE_SIZE,
        error_out=False,
    )
    completed_orders = Order.query.filter_by(
        restaurant_id=restaurant.id, status="Concluído",
    ).order_by(Order.created_at.desc(), Order.id.desc()).paginate(
        page=request.args.get("completed_page", 1, type=int), per_page=PAGE_SIZE,
        error_out=False,
    )
    products = Product.query.filter_by(restaurant_id=restaurant.id).order_by(
        Product.is_active.desc(), Product.name,
    ).paginate(
        page=request.args.get("products_page", 1, type=int), per_page=PAGE_SIZE,
        error_out=False,
    )
    return render_template("restaurant.html", restaurant=restaurant, counts=counts,
                           active_orders=active_orders, completed_orders=completed_orders,
                           products=products,
                           order_statuses=ORDER_STATUSES,
                           categories=Category.query.filter_by(
                               restaurant_id=restaurant.id,
                           ).order_by(Category.is_active.desc(), Category.name).all(),
                           active_categories=Category.query.filter_by(
                               restaurant_id=restaurant.id, is_active=True,
                           ).order_by(Category.name).all(),
                           delivery_rates=DeliveryRate.query.filter_by(
                               restaurant_id=restaurant.id,
                           ).order_by(DeliveryRate.state, DeliveryRate.city_key).all(),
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
    if order.delivery_fee_status == "pending" and status in ("Saiu para entrega", "Concluído"):
        abort(409, description="Confirme a taxa de entrega antes de finalizar o pedido.")
    order.status = status
    db.session.commit()
    flash(f"Status do pedido #{order.id} atualizado.", "success")
    return redirect(url_for("restaurant.dashboard") + "#pedidos")


@bp.post("/pedidos/<int:order_id>/taxa")
@require_restaurant
def confirm_order_delivery_fee(order_id):
    order = Order.query.filter_by(
        id=order_id, restaurant_id=current_user.restaurant_id,
        delivery_fee_status="pending",
    ).first_or_404()
    fee = _cents("delivery_fee")
    if fee is None:
        flash("Informe uma taxa de entrega válida.", "error")
        return redirect(url_for("restaurant.dashboard") + "#pedidos")
    total = max(0, order.subtotal_cents - order.discount_cents + fee)
    if total > MAX_CENTS:
        flash("O total do pedido excede o limite permitido.", "error")
        return redirect(url_for("restaurant.dashboard") + "#pedidos")
    updated = Order.query.filter_by(
        id=order.id, restaurant_id=current_user.restaurant_id,
        delivery_fee_status="pending",
    ).update({
        "delivery_fee_cents": fee,
        "total_cents": total,
        "delivery_fee_status": "confirmed",
    }, synchronize_session=False)
    if not updated:
        db.session.rollback()
        flash("Outro usuário já confirmou a taxa deste pedido.", "error")
        return redirect(url_for("restaurant.dashboard") + "#pedidos")
    _audit("order.delivery_fee.confirmed", "order", order.id, {"fee_cents": fee})
    db.session.commit()
    flash(f"Taxa do pedido #{order.id} confirmada.", "success")
    return redirect(url_for("restaurant.dashboard") + "#pedidos")


@bp.post("/entregas/taxas")
@require_feature("delivery")
def create_delivery_rate():
    city, city_key = normalize_delivery_city(request.form.get("city"))
    state = normalize_delivery_state(request.form.get("state"))
    fee = _cents("fee")
    if not city or not state or fee is None:
        abort(400, description="Informe cidade, UF e uma taxa válida.")
    existing = DeliveryRate.query.filter_by(
        restaurant_id=current_user.restaurant_id, city_key=city_key, state=state,
    ).first()
    if existing:
        flash("Já existe uma taxa cadastrada para essa cidade e UF.", "error")
        return redirect(url_for("restaurant.dashboard") + "#taxas-entrega")
    rate = DeliveryRate(
        restaurant_id=current_user.restaurant_id, city=city, city_key=city_key,
        state=state, fee_cents=fee,
    )
    try:
        db.session.add(rate)
        db.session.flush()
        _audit("delivery_rate.created", "delivery_rate", rate.id, {
            "city": city, "state": state, "fee_cents": fee,
        })
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("Já existe uma taxa cadastrada para essa cidade e UF.", "error")
        return redirect(url_for("restaurant.dashboard") + "#taxas-entrega")
    flash("Taxa de entrega cadastrada.", "success")
    return redirect(url_for("restaurant.dashboard") + "#taxas-entrega")


@bp.post("/entregas/taxas/<int:rate_id>")
@require_feature("delivery")
def update_delivery_rate(rate_id):
    rate = DeliveryRate.query.filter_by(
        id=rate_id, restaurant_id=current_user.restaurant_id,
    ).first_or_404()
    city, city_key = normalize_delivery_city(request.form.get("city"))
    state = normalize_delivery_state(request.form.get("state"))
    fee = _cents("fee")
    if not city or not state or fee is None:
        abort(400, description="Informe cidade, UF e uma taxa válida.")
    duplicate = DeliveryRate.query.filter(
        DeliveryRate.restaurant_id == current_user.restaurant_id,
        DeliveryRate.city_key == city_key,
        DeliveryRate.state == state,
        DeliveryRate.id != rate.id,
    ).first()
    if duplicate:
        flash("Já existe uma taxa cadastrada para essa cidade e UF.", "error")
        return redirect(url_for("restaurant.dashboard") + "#taxas-entrega")
    rate.city = city
    rate.city_key = city_key
    rate.state = state
    rate.fee_cents = fee
    try:
        _audit("delivery_rate.updated", "delivery_rate", rate.id, {
            "city": city, "state": state, "fee_cents": fee,
        })
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("Já existe uma taxa cadastrada para essa cidade e UF.", "error")
        return redirect(url_for("restaurant.dashboard") + "#taxas-entrega")
    flash("Taxa de entrega atualizada.", "success")
    return redirect(url_for("restaurant.dashboard") + "#taxas-entrega")


@bp.post("/entregas/taxas/<int:rate_id>/excluir")
@require_feature("delivery")
def delete_delivery_rate(rate_id):
    rate = DeliveryRate.query.filter_by(
        id=rate_id, restaurant_id=current_user.restaurant_id,
    ).first_or_404()
    _audit("delivery_rate.deleted", "delivery_rate", rate.id, {
        "city": rate.city, "state": rate.state,
    })
    db.session.delete(rate)
    db.session.commit()
    flash("Taxa de entrega removida. Pedidos registrados preservam a taxa original.", "success")
    return redirect(url_for("restaurant.dashboard") + "#taxas-entrega")


@bp.post("/perfil")
@require_restaurant
def update_profile():
    restaurant = current_user.restaurant
    name = request.form.get("name", "").strip()
    phone = re.sub(r"\D", "", request.form.get("phone", ""))
    if not name or len(name) > 120 or len(phone) < 10 or len(phone) > 30:
        flash("Informe um nome com até 120 caracteres e um WhatsApp válido com DDD.", "error")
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
    count = Category.query.filter_by(restaurant_id=restaurant.id, is_active=True).count()
    if not name or len(name) > 80:
        abort(400)
    if limit is not None and count >= limit:
        abort(403, description="O limite de categorias do plano foi atingido.")
    existing = Category.query.filter_by(restaurant_id=restaurant.id, name=name).first()
    if existing and existing.is_active:
        flash("Já existe uma categoria com esse nome.", "error")
        return redirect(url_for("restaurant.dashboard"))
    if existing:
        existing.is_active = True
        _audit("category.restored", "category", existing.id)
        db.session.commit()
        flash("Categoria restaurada.", "success")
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
    if Product.query.filter_by(category_id=category.id, is_active=True).first():
        flash("Remova ou mova os produtos antes de excluir a categoria.", "error")
        return redirect(url_for("restaurant.dashboard"))
    category.is_active = False
    _audit("category.archived", "category", category.id)
    db.session.commit()
    flash("Categoria arquivada. O histórico dos produtos foi preservado.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/categorias/<int:category_id>/restaurar")
@require_restaurant
def restore_category(category_id):
    category = Category.query.filter_by(
        id=category_id, restaurant_id=current_user.restaurant_id,
    ).first_or_404()
    if category.is_active:
        return redirect(url_for("restaurant.dashboard") + "#categorias")
    limit = current_user.restaurant.plan.category_limit
    active_count = Category.query.filter_by(
        restaurant_id=current_user.restaurant_id, is_active=True,
    ).count()
    if limit is not None and active_count >= limit:
        abort(403, description="O limite de categorias do plano foi atingido.")
    category.is_active = True
    _audit("category.restored", "category", category.id)
    db.session.commit()
    flash("Categoria restaurada.", "success")
    return redirect(url_for("restaurant.dashboard") + "#categorias")


@bp.post("/categorias/<int:category_id>")
@require_restaurant
def update_category(category_id):
    category = db.get_or_404(Category, category_id)
    if category.restaurant_id != current_user.restaurant_id:
        abort(404)
    name = request.form.get("name", "").strip()
    if not name or len(name) > 80:
        abort(400)
    duplicate = Category.query.filter(
        Category.restaurant_id == current_user.restaurant_id,
        Category.name == name,
        Category.id != category.id,
    ).first()
    if duplicate:
        flash("Já existe uma categoria com esse nome.", "error")
        return redirect(url_for("restaurant.dashboard"))
    category.name = name
    db.session.commit()
    flash("Categoria atualizada.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/produtos")
@require_restaurant
def create_product():
    restaurant = current_user.restaurant
    limit = restaurant.plan.product_limit
    count = Product.query.filter_by(restaurant_id=restaurant.id, is_active=True).count()
    category = db.session.get(Category, request.form.get("category_id", type=int))
    price = _cents("price")
    if not category or category.restaurant_id != restaurant.id or not category.is_active or price is None or price <= 0:
        abort(400)
    if limit is not None and count >= limit:
        abort(403, description="O limite de produtos do plano foi atingido.")
    name = request.form.get("name", "").strip()
    if not name or len(name) > MAX_PRODUCT_NAME_LENGTH:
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


@bp.get("/importar-foto")
@require_restaurant
def menu_import():
    return render_template(
        "menu_import.html",
        categories=Category.query.filter_by(
            restaurant_id=current_user.restaurant_id, is_active=True,
        ).order_by(Category.name).all(),
        files=[],
        products=None,
        warnings=[],
        error=None,
    )


@bp.post("/importar-foto/preview")
@require_restaurant
def preview_menu_import():
    uploads = request.files.getlist("files") or request.files.getlist("images")
    uploads = [upload for upload in uploads if upload and upload.filename]
    if not uploads:
        flash("Selecione ao menos uma imagem ou arquivo HTML.", "error")
        return redirect(url_for("restaurant.menu_import"))
    if len(uploads) > MAX_MENU_IMAGES:
        flash(f"Envie no máximo {MAX_MENU_IMAGES} arquivos por vez.", "error")
        return redirect(url_for("restaurant.menu_import"))

    categories = Category.query.filter_by(
        restaurant_id=current_user.restaurant_id, is_active=True,
    ).order_by(Category.name).all()
    try:
        products, filenames, warnings, category_count = extract_menu_products(
            uploads, categories,
        )
    except MenuImageError as error:
        flash(str(error), "error")
        return redirect(url_for("restaurant.menu_import"))
    except MenuOcrUnavailableError as error:
        flash(str(error), "error")
        return redirect(url_for("restaurant.menu_import"))

    if not products:
        flash(
            "Nenhum produto foi reconhecido. Verifique a qualidade da foto ou a estrutura DATA do HTML.",
            "error",
        )
        return redirect(url_for("restaurant.menu_import"))
    products = _annotate_menu_import_products(products)
    return render_template(
        "menu_import.html",
        categories=categories,
        files=filenames,
        products=products,
        warnings=warnings,
        category_count=category_count,
        error=None,
    )


@bp.post("/importar-foto/confirmar")
@require_restaurant
def confirm_menu_import():
    names = request.form.getlist("product_name")
    variations = request.form.getlist("variation")
    prices = request.form.getlist("price")
    category_names = request.form.getlist("category_name")
    error = None
    if not names or len(names) > MAX_MENU_PRODUCTS or not (
        len(names) == len(variations) == len(prices) == len(category_names)
    ):
        error = "A pré-visualização é inválida. Faça o reconhecimento das imagens novamente."
    else:
        products = _annotate_menu_import_products([
            {
                "name": name,
                "variation": variation,
                "price": price,
                "category_name": category_name,
            }
            for name, variation, price, category_name in zip(
                names, variations, prices, category_names,
            )
        ])
        if any(product["errors"] for product in products):
            return _render_menu_import_review(
                products,
                "Revise os itens destacados antes de confirmar a importação.",
            )

        restaurant = current_user.restaurant
        categories = Category.query.filter_by(
            restaurant_id=current_user.restaurant_id,
        ).all()
        categories_by_name = {
            normalize_menu_value(category.name): category
            for category in categories
        }
        new_category_names = {}
        product_specs = []
        seen_product_keys = {
            (
                normalize_menu_value(product.name),
                normalize_menu_value(product.category.name),
            )
            for product in Product.query.filter_by(
                restaurant_id=restaurant.id,
            ).all()
        }
        skipped_duplicates = 0
        for product in products:
            name = product["name"]
            variation = product["variation"]
            category_name = product["category_name"]
            price_cents = parse_product_price(product["price"])
            product_name = f"{name} ({variation})" if variation else name
            category_key = normalize_menu_value(category_name)
            if category_key not in categories_by_name:
                new_category_names.setdefault(category_key, category_name)
            product_key = (
                normalize_menu_value(product_name),
                category_key,
            )
            if product_key in seen_product_keys:
                skipped_duplicates += 1
                continue
            seen_product_keys.add(product_key)
            product_specs.append((product_name, price_cents, category_key))

    if error:
        return _render_menu_import_review(
            [
                {
                    "name": name,
                    "variation": variation,
                    "price": price,
                    "category_name": category_name,
                }
                for name, variation, price, category_name in zip(
                    names, variations, prices, category_names,
                )
            ],
            error,
        )

    category_limit = restaurant.plan.category_limit
    active_category_count = Category.query.filter_by(
        restaurant_id=restaurant.id, is_active=True,
    ).count()
    categories_to_restore = {
        category_key for category_key in new_category_names
        if category_key in categories_by_name and not categories_by_name[category_key].is_active
    }
    categories_to_restore.update(
        category_key for _, _, category_key in product_specs
        if category_key in categories_by_name and not categories_by_name[category_key].is_active
    )
    if (
        category_limit is not None
        and active_category_count + len(new_category_names) + len(categories_to_restore) > category_limit
    ):
        return _render_menu_import_review(
            products,
            "O limite de categorias do seu plano seria excedido. Edite ou remova algumas categorias.",
        )

    product_limit = restaurant.plan.product_limit
    current_count = Product.query.filter_by(
        restaurant_id=restaurant.id, is_active=True,
    ).count()
    if product_limit is not None and current_count + len(product_specs) > product_limit:
        return _render_menu_import_review(
            products,
            "O limite de produtos do seu plano seria excedido. Remova alguns itens ou altere o plano.",
        )

    for category_key, category_name in new_category_names.items():
        category = Category(
            restaurant_id=restaurant.id,
            name=category_name,
        )
        db.session.add(category)
        categories_by_name[category_key] = category
    for category_key in categories_to_restore:
        categories_by_name[category_key].is_active = True
    db.session.flush()
    db.session.add_all(
        Product(
            restaurant_id=restaurant.id,
            category_id=categories_by_name[category_key].id,
            name=name,
            description="",
            price_cents=price_cents,
            image_url="",
        )
        for name, price_cents, category_key in product_specs
    )
    db.session.commit()
    flash(
        f"{len(product_specs)} produto(s) importado(s); "
        f"{skipped_duplicates} duplicado(s) ignorado(s).",
        "success",
    )
    return redirect(url_for("restaurant.dashboard") + "#produtos")


@bp.post("/produtos/<int:product_id>/excluir")
@require_restaurant
def delete_product(product_id):
    product = db.get_or_404(Product, product_id)
    if product.restaurant_id != current_user.restaurant_id:
        abort(404)
    product.is_active = False
    product.is_featured = False
    _audit("product.archived", "product", product.id)
    db.session.commit()
    flash("Produto arquivado. Os pedidos anteriores preservam os dados registrados.", "success")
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
    active = request.form.get("is_active") == "yes"
    if (
        not category or category.restaurant_id != current_user.restaurant_id
        or not name or price is None or price <= 0
        or (not category.is_active and (active or category.id != product.category_id))
    ):
        abort(400)
    if len(name) > MAX_PRODUCT_NAME_LENGTH:
        abort(400)
    product.name = name
    product.description = request.form.get("description", "").strip()[:500]
    product.price_cents = price
    product.category_id = category.id
    product.image_url = _validate_image_url(request.form.get("image_url", ""))
    if active and not product.is_active:
        limit = current_user.restaurant.plan.product_limit
        active_count = Product.query.filter_by(
            restaurant_id=current_user.restaurant_id, is_active=True,
        ).count()
        if limit is not None and active_count >= limit:
            abort(403, description="O limite de produtos do plano foi atingido.")
    product.is_active = active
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
    if not name or len(name) > 80 or price is None:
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
    order_query = Order.query.filter_by(restaurant_id=restaurant.id).order_by(
        Order.created_at.desc(), Order.id.desc(),
    )
    orders = order_query.paginate(
        page=request.args.get("page", 1, type=int), per_page=PAGE_SIZE,
        error_out=False,
    )
    total_orders = Order.query.filter_by(restaurant_id=restaurant.id).count()
    total = db.session.query(db.func.sum(Order.total_cents)).filter(
        Order.restaurant_id == restaurant.id,
        Order.delivery_fee_status == "confirmed",
    ).scalar() or 0
    popular = {}
    if has_feature(restaurant, "advanced_reports"):
        snapshots = db.session.query(Order.items_json).filter_by(
            restaurant_id=restaurant.id,
        ).yield_per(500)
        for (items_json,) in snapshots:
            for item in json.loads(items_json or "[]"):
                popular[item["product"]] = popular.get(item["product"], 0) + item["quantity"]
    return render_template("reports.html", orders=orders, total=total,
                           total_orders=total_orders,
                           advanced=has_feature(restaurant, "advanced_reports"),
                           popular=sorted(popular.items(), key=lambda item: item[1], reverse=True)[:10])
