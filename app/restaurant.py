import json
import re
from .cloudinary_service import upload_product_image
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import BytesIO
from urllib.parse import urlparse
from zoneinfo import ZoneInfo
from sqlalchemy.orm import joinedload

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from .extensions import db
from .analytics import dashboard_stats
from .models import (
    MAX_PRODUCT_NAME_LENGTH,
    AuditLog,
    AddonGroup,
    Category,
    Combo,
    ComboItem,
    Coupon,
    DeliveryCity,
    DeliveryNeighborhood,
    Order,
    Product,
    ProductAddon,
    ProductReview,
    Promotion,
    PromotionBanner,
)
from .menu_import import (
    MAX_MENU_IMAGES,
    MAX_MENU_PRODUCTS,
    MenuImageError,
    MenuOcrUnavailableError,
    extract_menu_products,
    normalize_menu_value,
    parse_product_price,
)
from .permissions import (
    can_access_menu,
    get_current_restaurant,
    has_feature,
    is_trial_active,
    require_feature,
    require_restaurant,
    restaurant_query,
    restaurant_record_or_404,
)
from .qr_codes import (
    MAX_TABLES_PER_PDF,
    build_menu_qr_url,
    normalize_table_labels,
    normalize_table_label,
    render_qr_pdf,
    render_qr_png,
)
from .themes import COLOR_FIELDS, THEMES, build_theme, normalize_theme

bp = Blueprint("restaurant", __name__)


@bp.get("/estatisticas")
@require_restaurant
def statistics():
    days = request.args.get("period", 7, type=int)
    if days not in (7, 30):
        days = 7
    restaurant = get_current_restaurant()
    return render_template(
        "statistics.html", restaurant=restaurant,
        stats=dashboard_stats(restaurant.id, days=days),
    )


@bp.get("/avaliacoes")
@require_restaurant
def reviews():
    restaurant = get_current_restaurant()
    status = request.args.get("status", "all")
    rating = request.args.get("rating", "all")
    if status not in {"all", "pending", "published", "hidden"}:
        status = "all"
    if rating not in {"all", "1", "2", "3", "4", "5"}:
        rating = "all"
    query = restaurant_query(ProductReview, restaurant.id).options(
        joinedload(ProductReview.product),
    )
    if status != "all":
        query = query.filter(ProductReview.status == status)
    if rating != "all":
        query = query.filter(ProductReview.rating == int(rating))
    records = query.order_by(ProductReview.created_at.desc(), ProductReview.id.desc()).limit(300).all()
    counts = {
        state: restaurant_query(ProductReview, restaurant.id).filter_by(status=state).count()
        for state in ("pending", "published", "hidden")
    }
    return render_template(
        "reviews.html", restaurant=restaurant, reviews=records,
        status_filter=status, rating_filter=rating, counts=counts,
    )


@bp.post("/avaliacoes/<int:review_id>/moderacao")
@require_restaurant
def moderate_review(review_id):
    restaurant = get_current_restaurant()
    review = restaurant_query(ProductReview, restaurant.id).filter_by(id=review_id).first_or_404()
    new_status = request.form.get("status", "")
    if new_status not in {"published", "hidden"}:
        abort(400)
    if review.status != new_status:
        previous_status = review.status
        review.status = new_status
        review.moderated_at = datetime.now(timezone.utc)
        review.moderated_by_user_id = current_user.id
        db.session.add(AuditLog(
            actor_id=current_user.id, restaurant_id=restaurant.id,
            action="product_review.moderated", target_type="product_review",
            target_id=str(review.id),
            details_json=json.dumps({"previous_status": previous_status, "status": new_status}),
        ))
        db.session.commit()
        flash("Avaliação atualizada.", "success")
    return redirect(url_for("restaurant.reviews", status=request.args.get("status", "all"), rating=request.args.get("rating", "all")))


MAX_CENTS = 2_147_483_647
PAGE_SIZE = 20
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


def _audit(action, target_type, target_id, details=None):
    db.session.add(AuditLog(
        actor_id=current_user.id,
        restaurant_id=current_user.restaurant_id,
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        details_json=json.dumps(details or {}, ensure_ascii=False),
    ))


def _next_sort_order(model, restaurant_id, category_id=None):
    query = db.session.query(db.func.max(model.sort_order)).filter_by(
        restaurant_id=restaurant_id,
    )
    if category_id is not None:
        query = query.filter_by(category_id=category_id)
    maximum = query.scalar()
    return 0 if maximum is None else maximum + 1


def _validate_image_url(value):
    value = value.strip()[:500]
    if not value:
        return ""

    parsed = urlparse(value)

    if not (
        (parsed.scheme == "https" and parsed.netloc)
        or (
            not parsed.scheme
            and value.startswith("/")
            and not value.startswith("//")
        )
    ):
        abort(
            400,
            description="Use uma URL HTTPS ou caminho local para a imagem."
        )

    return value


def _get_product_image(restaurant_id, current_url=""):
    image = request.files.get("image_file")

    if image and image.filename:
        try:
            return upload_product_image(image, restaurant_id)

        except Exception as error:
            error_message = str(error)

            # Evita registrar credenciais nos logs.
            for key in (
                "CLOUDINARY_API_SECRET",
                "CLOUDINARY_API_KEY",
                "CLOUDINARY_CLOUD_NAME",
            ):
                secret = current_app.config.get(key)
                if secret:
                    error_message = error_message.replace(
                        str(secret), "[REDACTED]"
                    )

            current_app.logger.error(
                "Falha no upload do restaurante %s. Erro: %s: %s",
                restaurant_id,
                type(error).__name__,
                error_message,
            )

            abort(
                400,
                description="Não foi possível enviar a imagem. Verifique o formato e tente novamente."
            )

    image_url = request.form.get("image_url", "").strip()

    if image_url:
        return _validate_image_url(image_url)

    return current_url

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
    categories = restaurant_query(Category).filter_by(
        is_active=True,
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
    restaurant = get_current_restaurant()
    counts = {
        "products": restaurant_query(Product, restaurant.id).filter_by(
            is_active=True,
        ).count(),
        "categories": restaurant_query(Category, restaurant.id).filter_by(
            is_active=True,
        ).count(),
        "orders": restaurant_query(Order, restaurant.id).count(),
    }
    active_orders = restaurant_query(Order, restaurant.id).filter(
        Order.status != "Concluído",
    ).order_by(Order.created_at.desc(), Order.id.desc()).paginate(
        page=request.args.get("active_page", 1, type=int), per_page=PAGE_SIZE,
        error_out=False,
    )
    completed_orders = restaurant_query(Order, restaurant.id).filter_by(
        status="Concluído",
    ).order_by(Order.created_at.desc(), Order.id.desc()).paginate(
        page=request.args.get("completed_page", 1, type=int), per_page=PAGE_SIZE,
        error_out=False,
    )
    products = restaurant_query(Product, restaurant.id).order_by(
        Product.is_active.desc(), Product.name,
    ).paginate(
        page=request.args.get("products_page", 1, type=int), per_page=PAGE_SIZE,
        error_out=False,
    )
    combos = restaurant_query(Combo, restaurant.id).order_by(Combo.sort_order, Combo.name).all()
    addon_groups = restaurant_query(AddonGroup, restaurant.id).order_by(AddonGroup.sort_order, AddonGroup.name).all()
    associated_product_ids = {
        item.product_id for combo in combos for item in combo.components
    } | {product.id for group in addon_groups for product in group.products}
    combo_products_by_id = {product.id: product for product in products.items}
    if associated_product_ids:
        combo_products_by_id.update({
            product.id: product for product in restaurant_query(Product, restaurant.id).filter(
                Product.id.in_(associated_product_ids), Product.is_active.is_(True),
            ).all()
        })
    return render_template("restaurant.html", restaurant=restaurant, counts=counts,
                           active_orders=active_orders, completed_orders=completed_orders,
                           order_statuses=ORDER_STATUSES,
                           categories=restaurant_query(
                               Category, restaurant.id,
                           ).order_by(Category.is_active.desc(), Category.sort_order, Category.id).all(),
                           active_categories=restaurant_query(
                               Category, restaurant.id,
                           ).filter_by(is_active=True).order_by(Category.sort_order, Category.id).all(),
                           products=products,
                           combo_products=sorted(combo_products_by_id.values(), key=lambda product: (product.name.casefold(), product.id)),
                           combos=combos,
                           addon_groups=addon_groups,
                           delivery_cities=(
                               restaurant_query(
                                   DeliveryCity, restaurant.id,
                               ).order_by(DeliveryCity.name).all()
                               if has_feature(restaurant, "delivery") else []
                           ),
                           theme=normalize_theme(json.loads(restaurant.theme_json or "{}")),
                           themes=THEMES,
                           trial_active=is_trial_active(restaurant),
                           menu_access=can_access_menu(restaurant))


@bp.get("/organizar-cardapio")
@require_restaurant
def organize_menu():
    restaurant = get_current_restaurant()
    categories = restaurant_query(Category, restaurant.id).filter_by(
        is_active=True,
    ).order_by(Category.sort_order, Category.id).all()
    return render_template(
        "menu_order.html", restaurant=restaurant,
        product_order_groups=[
            (category, restaurant_query(Product, restaurant.id).filter_by(
                category_id=category.id, is_active=True,
            ).order_by(Product.sort_order, Product.id).all())
            for category in categories
        ],
    )


@bp.get("/combos-e-adicionais")
@require_restaurant
def commercial_catalog():
    restaurant = get_current_restaurant()
    return render_template(
        "commercial_catalog.html",
        restaurant=restaurant,
        combos=restaurant_query(Combo, restaurant.id).order_by(
            Combo.sort_order, Combo.name,
        ).all(),
        addon_groups=restaurant_query(AddonGroup, restaurant.id).order_by(
            AddonGroup.sort_order, AddonGroup.name,
        ).all(),
        combo_products=restaurant_query(Product, restaurant.id).filter_by(
            is_active=True,
        ).order_by(Product.name).all(),
        active_categories=restaurant_query(Category, restaurant.id).filter_by(
            is_active=True,
        ).order_by(Category.name).all(),
    )


@bp.post("/pedidos/<int:order_id>/status")
@require_restaurant
def update_order_status(order_id):
    order = restaurant_record_or_404(Order, order_id)
    status = request.form.get("status", "")
    if status not in ORDER_STATUSES:
        abort(400, description="Status de pedido inválido.")
    if status == "Cancelado" and order.status != "Cancelado" and order.coupon_use_reserved and order.coupon_id:
        coupon = restaurant_query(Coupon, order.restaurant_id).filter_by(id=order.coupon_id).first()
        if coupon and coupon.uses_count > 0:
            coupon.uses_count -= 1
        order.coupon_use_reserved = False
    order.status = status
    db.session.commit()
    flash(f"Status do pedido #{order.id} atualizado.", "success")
    return redirect(url_for("restaurant.dashboard") + "#pedidos")


@bp.post("/perfil")
@require_restaurant
def update_profile():
    restaurant = get_current_restaurant()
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
    db.session.commit()
    flash("Informações atualizadas.", "success")
    return redirect(url_for("restaurant.dashboard"))


def _delivery_rates_redirect():
    return redirect(url_for("restaurant.dashboard") + "#taxas-entrega")


@bp.post("/taxas-entrega/cidades")
@require_feature("delivery")
def create_delivery_city():
    name = request.form.get("name", "").strip()
    fee = _cents("default_fee")
    if not name or len(name) > 100 or fee is None:
        flash("Informe uma cidade e uma taxa padrão válida.", "error")
        return _delivery_rates_redirect()
    if restaurant_query(DeliveryCity).filter_by(name=name).first():
        flash("Essa cidade já está cadastrada.", "error")
        return _delivery_rates_redirect()
    db.session.add(DeliveryCity(
        restaurant_id=current_user.restaurant_id,
        name=name,
        default_fee_cents=fee,
    ))
    db.session.commit()
    flash("Cidade cadastrada.", "success")
    return _delivery_rates_redirect()


@bp.post("/taxas-entrega/cidades/<int:city_id>")
@require_feature("delivery")
def update_delivery_city(city_id):
    city = restaurant_record_or_404(DeliveryCity, city_id)
    name = request.form.get("name", "").strip()
    fee = _cents("default_fee")
    if not name or len(name) > 100 or fee is None:
        flash("Informe uma cidade e uma taxa padrão válida.", "error")
        return _delivery_rates_redirect()
    duplicate = restaurant_query(DeliveryCity).filter(
        DeliveryCity.name == name,
        DeliveryCity.id != city.id,
    ).first()
    if duplicate:
        flash("Essa cidade já está cadastrada.", "error")
        return _delivery_rates_redirect()
    city.name = name
    city.default_fee_cents = fee
    db.session.commit()
    flash("Cidade atualizada.", "success")
    return _delivery_rates_redirect()


@bp.post("/taxas-entrega/cidades/<int:city_id>/excluir")
@require_feature("delivery")
def delete_delivery_city(city_id):
    city = restaurant_record_or_404(DeliveryCity, city_id)
    db.session.delete(city)
    db.session.commit()
    flash("Cidade e bairros excluídos.", "success")
    return _delivery_rates_redirect()


@bp.post("/taxas-entrega/cidades/<int:city_id>/bairros")
@require_feature("delivery")
def create_delivery_neighborhood(city_id):
    city = restaurant_record_or_404(DeliveryCity, city_id)
    name = request.form.get("name", "").strip()
    fee_text = request.form.get("fee", "").strip()
    fee = None if not fee_text else _cents("fee")
    if not name or len(name) > 100 or (fee_text and fee is None):
        flash("Informe um bairro e uma taxa válida ou deixe a taxa em branco.", "error")
        return _delivery_rates_redirect()
    if restaurant_query(DeliveryNeighborhood).filter(
        DeliveryNeighborhood.city_id == city.id,
        DeliveryNeighborhood.name == name,
    ).first():
        flash("Esse bairro já está cadastrado nesta cidade.", "error")
        return _delivery_rates_redirect()
    db.session.add(DeliveryNeighborhood(city_id=city.id, name=name, fee_cents=fee))
    db.session.commit()
    flash("Bairro cadastrado.", "success")
    return _delivery_rates_redirect()


@bp.post("/taxas-entrega/bairros/<int:neighborhood_id>")
@require_feature("delivery")
def update_delivery_neighborhood(neighborhood_id):
    neighborhood = restaurant_record_or_404(DeliveryNeighborhood, neighborhood_id)
    name = request.form.get("name", "").strip()
    fee_text = request.form.get("fee", "").strip()
    fee = None if not fee_text else _cents("fee")
    if not name or len(name) > 100 or (fee_text and fee is None):
        flash("Informe um bairro e uma taxa válida ou deixe a taxa em branco.", "error")
        return _delivery_rates_redirect()
    duplicate = restaurant_query(DeliveryNeighborhood).filter(
        DeliveryNeighborhood.city_id == neighborhood.city_id,
        DeliveryNeighborhood.name == name,
        DeliveryNeighborhood.id != neighborhood.id,
    ).first()
    if duplicate:
        flash("Esse bairro já está cadastrado nesta cidade.", "error")
        return _delivery_rates_redirect()
    neighborhood.name = name
    neighborhood.fee_cents = fee
    db.session.commit()
    flash("Bairro atualizado.", "success")
    return _delivery_rates_redirect()


@bp.post("/taxas-entrega/bairros/<int:neighborhood_id>/excluir")
@require_feature("delivery")
def delete_delivery_neighborhood(neighborhood_id):
    neighborhood = restaurant_record_or_404(DeliveryNeighborhood, neighborhood_id)
    db.session.delete(neighborhood)
    db.session.commit()
    flash("Bairro excluído.", "success")
    return _delivery_rates_redirect()


@bp.post("/categorias")
@require_restaurant
def create_category():
    restaurant = get_current_restaurant()
    name = request.form.get("name", "").strip()
    limit = restaurant.plan.category_limit
    count = restaurant_query(Category, restaurant.id).filter_by(is_active=True).count()
    if not name or len(name) > 80:
        abort(400)
    if limit is not None and count >= limit:
        abort(403, description="O limite de categorias do plano foi atingido.")
    existing = restaurant_query(Category, restaurant.id).filter_by(name=name).first()
    if existing and existing.is_active:
        flash("Já existe uma categoria com esse nome.", "error")
        return redirect(url_for("restaurant.dashboard"))
    if existing:
        existing.is_active = True
        _audit("category.restored", "category", existing.id)
        db.session.commit()
        flash("Categoria restaurada.", "success")
        return redirect(url_for("restaurant.dashboard") + "#categorias")
    db.session.add(Category(restaurant_id=restaurant.id, name=name,
                            sort_order=_next_sort_order(Category, restaurant.id)))
    db.session.commit()
    flash("Categoria criada.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/categorias/<int:category_id>/excluir")
@require_restaurant
def delete_category(category_id):
    category = restaurant_record_or_404(Category, category_id)
    if restaurant_query(Product).filter_by(
        category_id=category.id, is_active=True,
    ).first():
        flash("Remova ou mova os produtos ativos antes de arquivar a categoria.", "error")
        return redirect(url_for("restaurant.dashboard"))
    category.is_active = False
    _audit("category.archived", "category", category.id)
    db.session.commit()
    flash("Categoria arquivada. O histórico dos produtos foi preservado.", "success")
    return redirect(url_for("restaurant.dashboard") + "#categorias")


@bp.post("/categorias/<int:category_id>/restaurar")
@require_restaurant
def restore_category(category_id):
    category = restaurant_record_or_404(Category, category_id)
    if category.is_active:
        return redirect(url_for("restaurant.dashboard") + "#categorias")
    limit = current_user.restaurant.plan.category_limit
    active_count = restaurant_query(Category).filter_by(is_active=True).count()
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
    category = restaurant_record_or_404(Category, category_id)
    name = request.form.get("name", "").strip()
    if not name or len(name) > 80:
        abort(400)
    duplicate = restaurant_query(Category).filter(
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
    restaurant = get_current_restaurant()
    limit = restaurant.plan.product_limit
    count = restaurant_query(Product, restaurant.id).filter_by(
        is_active=True,
    ).count()
    category_id = request.form.get("category_id", type=int)
    category = (
        restaurant_record_or_404(Category, category_id)
        if category_id else None
    )
    price = _cents("price")
    if (
        not category or not category.is_active or price is None or price <= 0
    ):
        abort(400)
    if limit is not None and count >= limit:
        abort(403, description="O limite de produtos do plano foi atingido.")
    name = request.form.get("name", "").strip()
    if not name or len(name) > MAX_PRODUCT_NAME_LENGTH:
        abort(400)
    product = Product(
        restaurant_id=restaurant.id, category_id=category.id, name=name,
        description=request.form.get("description", "").strip()[:500],
        price_cents=price,
        image_url=_get_product_image(restaurant.id),
        sort_order=_next_sort_order(Product, restaurant.id, category.id),
    )
    db.session.add(product)
    db.session.commit()
    flash("Produto criado.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/produtos/<int:product_id>/duplicar")
@require_restaurant
def duplicate_product(product_id):
    source = restaurant_record_or_404(Product, product_id)
    restaurant = get_current_restaurant()
    limit = restaurant.plan.product_limit
    active_count = restaurant_query(Product, restaurant.id).filter_by(is_active=True).count()
    if limit is not None and active_count >= limit:
        abort(403, description="O limite de produtos do plano foi atingido.")
    copy_suffix = " (cópia)"
    copy_name = (source.name[:MAX_PRODUCT_NAME_LENGTH - len(copy_suffix)] + copy_suffix)
    clone = Product(
        restaurant_id=restaurant.id, category_id=source.category_id,
        name=copy_name, description=source.description,
        price_cents=source.price_cents, image_url=source.image_url,
        is_active=True, is_available=source.is_available,
        is_featured=source.is_featured if has_feature(restaurant, "featured_products") else False,
        available_from=source.available_from if has_feature(restaurant, "availability_schedule") else None,
        available_until=source.available_until if has_feature(restaurant, "availability_schedule") else None,
        sort_order=_next_sort_order(Product, restaurant.id, source.category_id),
    )
    db.session.add(clone)
    db.session.flush()
    for addon in source.addons:
        db.session.add(ProductAddon(product_id=clone.id, name=addon.name,
                                    price_cents=addon.price_cents, is_active=addon.is_active))
    if has_feature(restaurant, "addons"):
        for group in source.addon_groups:
            group_copy = AddonGroup(
                restaurant_id=restaurant.id, name=group.name,
                description=group.description, min_choices=group.min_choices,
                max_choices=group.max_choices, is_active=group.is_active,
                sort_order=group.sort_order,
            )
            group_copy.options = [ProductAddon(
                name=option.name, price_cents=option.price_cents,
                is_active=option.is_active,
            ) for option in group.options]
            group_copy.products = [clone]
            db.session.add(group_copy)
    _audit("product.duplicated", "product", clone.id, {"source_id": source.id})
    db.session.commit()
    flash("Produto duplicado. Revise a cópia antes de usá-la.", "success")
    return redirect(url_for("restaurant.dashboard") + "#produtos")


@bp.post("/categorias/ordenar")
@require_restaurant
def reorder_categories():
    payload = request.get_json(silent=True) or {}
    ids = payload.get("ids")
    if not isinstance(ids, list) or not ids or any(type(value) is not int for value in ids):
        abort(400)
    restaurant = get_current_restaurant()
    categories = restaurant_query(Category, restaurant.id).filter_by(is_active=True).all()
    by_id = {category.id: category for category in categories}
    if len(ids) != len(set(ids)) or set(ids) != set(by_id):
        abort(400)
    for position, category_id in enumerate(ids):
        by_id[category_id].sort_order = position
    db.session.commit()
    return jsonify(ok=True)


@bp.post("/categorias/<int:category_id>/ordenar-produtos")
@require_restaurant
def reorder_products(category_id):
    category = restaurant_record_or_404(Category, category_id)
    if not category.is_active:
        abort(400)
    payload = request.get_json(silent=True) or {}
    ids = payload.get("ids")
    if not isinstance(ids, list) or not ids or any(type(value) is not int for value in ids):
        abort(400)
    products = restaurant_query(Product, category.restaurant_id).filter_by(
        category_id=category.id, is_active=True,
    ).all()
    by_id = {product.id: product for product in products}
    if len(ids) != len(set(ids)) or set(ids) != set(by_id):
        abort(400)
    for position, product_id in enumerate(ids):
        by_id[product_id].sort_order = position
    db.session.commit()
    return jsonify(ok=True)


@bp.get("/importar-foto")
@require_restaurant
def menu_import():
    return render_template(
        "menu_import.html",
        categories=restaurant_query(Category).filter_by(
            is_active=True,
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

    categories = restaurant_query(Category).filter_by(
        is_active=True,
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
        all_categories = restaurant_query(Category).all()
        categories_by_name = {
            normalize_menu_value(category.name): category
            for category in all_categories if category.is_active
        }
        archived_categories_by_name = {
            normalize_menu_value(category.name): category
            for category in all_categories if not category.is_active
        }
        restored_categories = {}
        new_category_names = {}
        product_specs = []
        seen_product_keys = {
            (
                normalize_menu_value(product.name),
                normalize_menu_value(product.category.name),
            )
            for product in restaurant_query(Product, restaurant.id).all()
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
                archived_category = archived_categories_by_name.get(category_key)
                if archived_category:
                    categories_by_name[category_key] = archived_category
                    restored_categories[category_key] = archived_category
                else:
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
    active_category_count = sum(
        category.is_active for category in all_categories
    )
    if (
        category_limit is not None
        and active_category_count + len(restored_categories)
        + len(new_category_names) > category_limit
    ):
        return _render_menu_import_review(
            products,
            "O limite de categorias do seu plano seria excedido. Edite ou remova algumas categorias.",
        )

    product_limit = restaurant.plan.product_limit
    current_count = restaurant_query(Product, restaurant.id).filter_by(
        is_active=True,
    ).count()
    if product_limit is not None and current_count + len(product_specs) > product_limit:
        return _render_menu_import_review(
            products,
            "O limite de produtos do seu plano seria excedido. Remova alguns itens ou altere o plano.",
        )

    for category in restored_categories.values():
        category.is_active = True
        _audit("category.restored", "category", category.id)
    for category_key, category_name in new_category_names.items():
        category = Category(
            restaurant_id=restaurant.id,
            name=category_name,
            sort_order=_next_sort_order(Category, restaurant.id),
        )
        db.session.add(category)
        categories_by_name[category_key] = category
    db.session.flush()
    product_order = {}
    new_products = []
    for name, price_cents, category_key in product_specs:
        category_id = categories_by_name[category_key].id
        if category_id not in product_order:
            product_order[category_id] = _next_sort_order(Product, restaurant.id, category_id)
        new_products.append(Product(
            restaurant_id=restaurant.id, category_id=category_id,
            name=name, description="", price_cents=price_cents,
            image_url="", sort_order=product_order[category_id],
        ))
        product_order[category_id] += 1
    db.session.add_all(new_products)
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
    product = restaurant_record_or_404(Product, product_id)
    product.is_active = False
    _audit("product.archived", "product", product.id)
    db.session.commit()
    flash("Produto arquivado. Os pedidos anteriores preservam os dados registrados.", "success")
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/produtos/<int:product_id>")
@require_restaurant
def update_product(product_id):
    product = restaurant_record_or_404(Product, product_id)

    category_id = request.form.get("category_id", type=int)

    category = (
        restaurant_record_or_404(Category, category_id)
        if category_id else None
    )

    price = _cents("price")
    name = request.form.get("name", "").strip()
    active = request.form.get("is_active") == "yes"

    if (
        not category or not name or price is None or price <= 0
        or (
            not category.is_active
            and (active or category.id != product.category_id)
        )
    ):
        abort(400)

    if len(name) > MAX_PRODUCT_NAME_LENGTH:
        abort(400)

    if active and not product.is_active:
        limit = current_user.restaurant.plan.product_limit
        active_count = restaurant_query(
            Product
        ).filter_by(is_active=True).count()

        if limit is not None and active_count >= limit:
            abort(
                403,
                description="O limite de produtos do plano foi atingido."
            )

    product.name = name
    product.description = request.form.get(
        "description", ""
    ).strip()[:500]

    product.price_cents = price

    if product.category_id != category.id:
        product.sort_order = _next_sort_order(
            Product,
            product.restaurant_id,
            category.id
        )

    product.category_id = category.id
    product.is_active = active

    if "is_available" in request.form:
        product.is_available = (
            request.form.get("is_available") == "yes"
        )

    if has_feature(current_user.restaurant, "featured_products"):
        product.is_featured = (
            request.form.get("is_featured") == "yes"
        )

    if has_feature(current_user.restaurant, "availability_schedule"):
        product.available_from = _datetime_field("available_from")
        product.available_until = _datetime_field("available_until")

        if (
            product.available_from
            and product.available_until
            and product.available_until <= product.available_from
        ):
            abort(400)

    elif (
        product.is_featured
        or product.available_from
        or product.available_until
    ):
        product.is_featured = False
        product.available_from = None
        product.available_until = None

    product.image_url = _get_product_image(
        product.restaurant_id,
        product.image_url,
    )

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
    product = restaurant_record_or_404(Product, product_id)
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
    addon = restaurant_record_or_404(ProductAddon, addon_id)
    db.session.delete(addon)
    db.session.commit()
    return redirect(url_for("restaurant.dashboard"))


@bp.post("/produtos/<int:product_id>/disponibilidade")
@require_restaurant
def toggle_product_availability(product_id):
    product = restaurant_record_or_404(Product, product_id)
    product.is_available = not product.is_available
    db.session.commit()
    return redirect(url_for("restaurant.dashboard") + "#produtos")


@bp.post("/grupos-adicionais")
@require_feature("addons")
def create_addon_group():
    restaurant = get_current_restaurant()
    name = request.form.get("name", "").strip()
    description = request.form.get("description", "").strip()[:250]
    try:
        minimum = int(request.form.get("min_choices", "0"))
        maximum = int(request.form.get("max_choices", "1"))
        product_ids = [int(value) for value in request.form.getlist("product_ids")]
    except (TypeError, ValueError):
        abort(400)
    if not name or len(name) > 80 or not 0 <= minimum <= maximum <= 20 or not product_ids:
        abort(400)
    products = restaurant_query(Product, restaurant.id).filter(
        Product.id.in_(set(product_ids)), Product.is_active.is_(True),
    ).all()
    if len(products) != len(set(product_ids)):
        abort(404)
    group = AddonGroup(restaurant_id=restaurant.id, name=name, description=description,
                       min_choices=minimum, max_choices=maximum, products=products)
    db.session.add(group)
    db.session.commit()
    flash("Grupo de adicionais criado. Adicione opções na lista abaixo.", "success")
    return redirect(url_for("restaurant.commercial_catalog") + "#adicionais")


@bp.post("/grupos-adicionais/<int:group_id>")
@require_feature("addons")
def update_addon_group(group_id):
    group = restaurant_record_or_404(AddonGroup, group_id)
    try:
        minimum = int(request.form.get("min_choices", "0"))
        maximum = int(request.form.get("max_choices", "1"))
        product_ids = [int(value) for value in request.form.getlist("product_ids")]
    except (TypeError, ValueError):
        abort(400)
    name = request.form.get("name", "").strip()
    products = restaurant_query(Product, group.restaurant_id).filter(
        Product.id.in_(set(product_ids)), Product.is_active.is_(True),
    ).all() if product_ids else []
    if not name or len(name) > 80 or not 0 <= minimum <= maximum <= 20 or len(products) != len(set(product_ids)):
        abort(400)
    group.name = name
    group.description = request.form.get("description", "").strip()[:250]
    group.min_choices, group.max_choices, group.products = minimum, maximum, products
    group.is_active = request.form.get("is_active") == "yes"
    db.session.commit()
    return redirect(url_for("restaurant.commercial_catalog") + "#adicionais")


@bp.post("/grupos-adicionais/<int:group_id>/opcoes")
@require_feature("addons")
def create_addon_group_option(group_id):
    group = restaurant_record_or_404(AddonGroup, group_id)
    name = request.form.get("name", "").strip()
    price = _cents("price")
    if not name or len(name) > 80 or price is None:
        abort(400)
    group.options.append(ProductAddon(name=name, price_cents=price, is_active=True))
    db.session.commit()
    return redirect(url_for("restaurant.commercial_catalog") + "#adicionais")


@bp.post("/grupos-adicionais/<int:group_id>/opcoes/<int:addon_id>")
@require_feature("addons")
def update_addon_group_option(group_id, addon_id):
    group = restaurant_record_or_404(AddonGroup, group_id)
    addon = restaurant_record_or_404(ProductAddon, addon_id)
    if addon.group_id != group.id:
        abort(404)
    name = request.form.get("name", "").strip()
    price = _cents("price")
    if not name or len(name) > 80 or price is None:
        abort(400)
    addon.name, addon.price_cents = name, price
    db.session.commit()
    return redirect(url_for("restaurant.commercial_catalog") + "#adicionais")


@bp.post("/adicionais/<int:addon_id>/disponibilidade")
@require_feature("addons")
def toggle_addon_availability(addon_id):
    addon = restaurant_record_or_404(ProductAddon, addon_id)
    addon.is_active = not addon.is_active
    db.session.commit()
    return redirect(url_for("restaurant.commercial_catalog") + "#adicionais")


@bp.post("/combos")
@require_restaurant
def create_combo():
    restaurant = get_current_restaurant()
    category_id = request.form.get("category_id", type=int)
    category = restaurant_record_or_404(Category, category_id) if category_id else None
    name = request.form.get("name", "").strip()
    price = _cents("price")
    reference_text = request.form.get("reference_price", "").strip()
    reference = _cents("reference_price") if reference_text else None
    try:
        pairs = [(int(pid), int(request.form.get(f"quantity_{pid}", "1")))
                 for pid in request.form.getlist("product_ids")]
    except (TypeError, ValueError):
        abort(400)
    products = restaurant_query(Product, restaurant.id).filter(
        Product.id.in_({pid for pid, _ in pairs}), Product.is_active.is_(True),
    ).all() if pairs else []
    if (not category or not category.is_active or not name or len(name) > 255
        or price is None or price <= 0 or (reference_text and reference is None)
        or (reference is not None and reference < price) or not pairs
        or len(products) != len({pid for pid, _ in pairs})
        or any(qty < 1 or qty > 99 for _, qty in pairs)):
        abort(400)
    combo = Combo(restaurant_id=restaurant.id, category_id=category.id, name=name,
                  description=request.form.get("description", "").strip()[:500],
                  image_url=_validate_image_url(request.form.get("image_url", "")),
                  price_cents=price, reference_price_cents=reference,
                  sort_order=request.form.get("sort_order", type=int) or 0)
    combo.components = [ComboItem(product_id=pid, quantity=qty) for pid, qty in pairs]
    db.session.add(combo)
    db.session.commit()
    flash("Combo criado.", "success")
    return redirect(url_for("restaurant.commercial_catalog") + "#combos")


@bp.post("/combos/<int:combo_id>")
@require_restaurant
def update_combo(combo_id):
    combo = restaurant_record_or_404(Combo, combo_id)
    category_id = request.form.get("category_id", type=int)
    category = restaurant_record_or_404(Category, category_id) if category_id else None
    name = request.form.get("name", "").strip()
    price = _cents("price")
    reference_text = request.form.get("reference_price", "").strip()
    reference = _cents("reference_price") if reference_text else None
    try:
        pairs = [(int(pid), int(request.form.get(f"quantity_{pid}", "1")))
                 for pid in request.form.getlist("product_ids")]
    except (TypeError, ValueError):
        abort(400)
    products = restaurant_query(Product, combo.restaurant_id).filter(
        Product.id.in_({pid for pid, _ in pairs}), Product.is_active.is_(True),
    ).all() if pairs else []
    if (not category or not category.is_active or not name or len(name) > 255 or price is None
        or price <= 0 or (reference_text and reference is None)
        or (reference is not None and reference < price) or not pairs
        or len(products) != len({pid for pid, _ in pairs})
        or any(qty < 1 or qty > 99 for _, qty in pairs)):
        abort(400)
    combo.category_id, combo.name, combo.price_cents = category.id, name, price
    combo.reference_price_cents = reference
    combo.description = request.form.get("description", "").strip()[:500]
    combo.image_url = _validate_image_url(request.form.get("image_url", ""))
    combo.sort_order = request.form.get("sort_order", type=int) or 0
    combo.is_active = request.form.get("is_active") == "yes"
    combo.is_available = request.form.get("is_available") == "yes"
    combo.components = [ComboItem(product_id=pid, quantity=qty) for pid, qty in pairs]
    db.session.commit()
    return redirect(url_for("restaurant.commercial_catalog") + "#combos")


@bp.post("/personalizacao")
@require_restaurant
def update_customization():
    restaurant = get_current_restaurant()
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
    if restaurant_query(Coupon, restaurant.id).filter_by(code=code).first():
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
    coupon = restaurant_record_or_404(Coupon, coupon_id)
    coupon.is_active = False
    db.session.commit()
    return redirect(url_for("offers_admin.promotions_page"))


def _qr_page(restaurant, tables=None, error=None, status=200):
    theme = normalize_theme(json.loads(restaurant.theme_json or "{}"))
    menu_url = build_menu_qr_url(
        current_app.config["APP_BASE_URL"], restaurant.slug,
    )
    return render_template(
        "qr_codes.html", restaurant=restaurant, theme=theme,
        menu_url=menu_url, tables=tables or [], table_limit=MAX_TABLES_PER_PDF,
        error=error,
    ), status


@bp.get("/qrcode")
@require_feature("qr_code")
def qr_codes():
    return _qr_page(get_current_restaurant())


@bp.post("/qrcode")
@require_feature("qr_code")
def generate_table_qr_codes():
    restaurant = get_current_restaurant()
    raw_tables = request.form.get("tables", "")
    try:
        labels = normalize_table_labels([
            line for line in raw_tables.splitlines() if line.strip()
        ])
    except ValueError as error:
        return _qr_page(restaurant, error=str(error), status=400)
    return _qr_page(restaurant, tables=labels)


@bp.get("/qrcode.png")
@require_feature("qr_code")
def qr_code():
    from flask import send_file

    restaurant = get_current_restaurant()
    raw_table = request.args.get("mesa")
    try:
        table = normalize_table_label(raw_table) if raw_table is not None else None
    except ValueError as error:
        abort(400, description=str(error))
    url = build_menu_qr_url(
        current_app.config["APP_BASE_URL"], restaurant.slug, table,
    )
    return send_file(
        BytesIO(render_qr_png(url, restaurant.name, table)), mimetype="image/png",
        download_name="cardapio-qr.png" if table is None else "mesa-qr.png",
    )


@bp.post("/qrcode.pdf")
@require_feature("qr_code")
def download_qr_codes_pdf():
    from flask import send_file

    restaurant = get_current_restaurant()
    raw_tables = request.form.get("tables", "")
    try:
        labels = normalize_table_labels([
            line for line in raw_tables.splitlines() if line.strip()
        ])
    except ValueError as error:
        return _qr_page(restaurant, error=str(error), status=400)
    base_url = current_app.config["APP_BASE_URL"]
    codes = [
        (label, build_menu_qr_url(base_url, restaurant.slug, label))
        for label in labels
    ]
    pdf = render_qr_pdf(codes, restaurant.name, base_url, restaurant.slug)
    return send_file(
        BytesIO(pdf), mimetype="application/pdf", as_attachment=True,
        download_name="qrcodes-mesas.pdf",
    )


@bp.get("/relatorios")
@require_feature("basic_reports")
def reports():
    restaurant = current_user.restaurant
    order_query = restaurant_query(Order, restaurant.id).order_by(
        Order.created_at.desc(), Order.id.desc(),
    )
    orders = order_query.paginate(
        page=request.args.get("page", 1, type=int), per_page=PAGE_SIZE,
        error_out=False,
    )
    total_orders = restaurant_query(Order, restaurant.id).count()
    total = db.session.query(db.func.sum(Order.total_cents)).filter(
        Order.restaurant_id == restaurant.id,
    ).scalar() or 0
    popular = {}
    if has_feature(restaurant, "advanced_reports"):
        snapshots = db.session.query(Order.items_json).filter(
            Order.restaurant_id == restaurant.id,
        ).yield_per(500)
        for (items_json,) in snapshots:
            for item in json.loads(items_json or "[]"):
                popular[item["product"]] = popular.get(item["product"], 0) + item["quantity"]
    return render_template("reports.html", orders=orders, total=total,
                           total_orders=total_orders,
                           advanced=has_feature(restaurant, "advanced_reports"),
                           popular=sorted(popular.items(), key=lambda item: item[1], reverse=True)[:10])
