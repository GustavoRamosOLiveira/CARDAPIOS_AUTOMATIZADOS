import json
import re
import secrets
import uuid
from datetime import datetime, timezone, timedelta
from hashlib import sha256
from urllib.parse import quote

from flask import Blueprint, abort, current_app, g, jsonify, render_template, request, session
from sqlalchemy import false, func, or_, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import SQLAlchemyError

from .extensions import db
from .models import (
    AuditLog,
    AnalyticsEvent,
    AddonGroup,
    Category,
    Combo,
    Coupon,
    DeliveryCity,
    DeliveryNeighborhood,
    Order,
    Product,
    ProductReview,
    ProductAddon,
    PromotionBanner,
    Restaurant,
)
from .models import Plan
from .models import LandingPageConfig
from .landing_page import validate_landing_page, video_embed_url
from .permissions import can_access_menu, has_feature, restaurant_query
from .themes import normalize_theme
from .offers import active_promotions, promotional_price


def reserve_coupon_usage(coupon_id, restaurant_id):
    now = datetime.now(timezone.utc)
    conditions = [Coupon.id == coupon_id, Coupon.restaurant_id == restaurant_id,
                  Coupon.is_active.is_(True), or_(Coupon.starts_at.is_(None), Coupon.starts_at <= now),
                  or_(Coupon.expires_at.is_(None), Coupon.expires_at > now)]
    conditions.append(or_(Coupon.max_uses.is_(None), Coupon.uses_count < Coupon.max_uses))
    result = db.session.execute(update(Coupon).where(*conditions).values(uses_count=Coupon.uses_count + 1))
    return result.rowcount == 1

bp = Blueprint("menu", __name__)


@bp.get("/health")
def health_check():
    try:
        db.session.execute(text("SELECT 1"))
    except SQLAlchemyError as error:
        db.session.rollback()
        current_app.logger.error(
            "health_check_failed request_id=%s error_type=%s",
            getattr(g, "request_id", None), type(error).__name__,
        )
        return jsonify(status="unhealthy", database="unavailable"), 503
    return jsonify(status="ok", database="ok")


@bp.get("/")
def home():
    plans = sorted(
        Plan.query.filter_by(is_active=True).all(),
        key=lambda plan: (
            plan.official_price_cents is None,
            plan.official_price_cents or 0,
        ),
    )
    return render_template(
        "home.html", plans=plans, landing=_published_landing(),
        video_embed_url=video_embed_url,
    )


def _published_landing():
    record = db.session.get(LandingPageConfig, 1)
    if not record or not record.published_json:
        return None
    try:
        return validate_landing_page(json.loads(record.published_json))
    except (ValueError, TypeError, json.JSONDecodeError):
        current_app.logger.error("published_landing_page_invalid")
        return None


@bp.get("/como-funciona")
def presentation():
    return render_template(
        "presentation.html", landing=_published_landing(),
        video_embed_url=video_embed_url,
    )


@bp.get("/<slug>")
def public_menu(slug):
    restaurant = Restaurant.query.filter_by(slug=slug).first_or_404()
    if restaurant.access_override == "blocked":
        return render_template(
            "service_unavailable.html",
            blocked_panel=False,
        ), 503
    if not can_access_menu(restaurant):
        abort(404)
    _record_menu_view(restaurant)
    categories = restaurant_query(Category, restaurant.id).filter_by(
        is_active=True,
    ).order_by(Category.sort_order, Category.id).all()
    products = restaurant_query(Product, restaurant.id).filter_by(
        is_active=True,
    ).order_by(Product.category_id, Product.sort_order, Product.id).all()
    combos = restaurant_query(Combo, restaurant.id).filter_by(is_active=True).order_by(
        Combo.sort_order, Combo.name,
    ).all()
    now = datetime.now(timezone.utc)
    promotions = active_promotions(restaurant.id, now)
    promotion_prices = {}
    for product in products:
        price, promotion = promotional_price(product.price_cents, product.id, product.category_id, promotions)
        if promotion:
            promotion_prices[product.id] = (price, promotion)
    combo_prices = {}
    for combo in combos:
        price, promotion = promotional_price(combo.price_cents, None, combo.category_id, promotions)
        if promotion:
            combo_prices[combo.id] = (price, promotion)
    promotion_banners = []
    if has_feature(restaurant, "banners"):
        promotion_banners = restaurant_query(PromotionBanner, restaurant.id).filter(
            PromotionBanner.is_active.is_(True),
            or_(PromotionBanner.starts_at.is_(None), PromotionBanner.starts_at <= now),
            or_(PromotionBanner.ends_at.is_(None), PromotionBanner.ends_at > now),
        ).order_by(PromotionBanner.sort_order, PromotionBanner.id).all()
    if has_feature(restaurant, "availability_schedule"):
        products = [product for product in products if not (
            (product.available_from and _as_utc(product.available_from) > now)
            or (product.available_until and _as_utc(product.available_until) <= now)
        )]
    product_ids = [product.id for product in products]
    review_summaries = {}
    review_comments = {}
    if product_ids:
        rows = db.session.query(
            ProductReview.product_id,
            func.avg(ProductReview.rating),
            func.count(ProductReview.id),
        ).filter(
            ProductReview.restaurant_id == restaurant.id,
            ProductReview.product_id.in_(product_ids),
            ProductReview.status == "published",
        ).group_by(ProductReview.product_id).all()
        review_summaries = {
            product_id: {"average": round(float(average), 1), "count": count}
            for product_id, average, count in rows
        }
        recent_reviews = ProductReview.query.filter(
            ProductReview.restaurant_id == restaurant.id,
            ProductReview.product_id.in_(product_ids),
            ProductReview.status == "published",
            ProductReview.comment != "",
        ).order_by(ProductReview.created_at.desc(), ProductReview.id.desc()).limit(200).all()
        for review in recent_reviews:
            reviews = review_comments.setdefault(review.product_id, [])
            if len(reviews) < 3:
                reviews.append(review)
    if not session.get("review_visitor_token"):
        session["review_visitor_token"] = secrets.token_urlsafe(32)
    theme = normalize_theme(json.loads(restaurant.theme_json or "{}"))
    delivery_cities = (
        restaurant_query(DeliveryCity, restaurant.id).order_by(
            DeliveryCity.name,
        ).all()
        if has_feature(restaurant, "delivery") else []
    )
    return render_template("menu.html", restaurant=restaurant, categories=categories,
                           products=products, combos=combos,
                           addon_groups=restaurant_query(AddonGroup, restaurant.id).filter_by(is_active=True).order_by(AddonGroup.sort_order).all(),
                           theme=theme,
                           delivery_cities=delivery_cities, has_feature=has_feature,
                           promotion_prices=promotion_prices, combo_prices=combo_prices,
                           promotion_banners=promotion_banners,
                           review_summaries=review_summaries,
                           review_comments=review_comments)


def _review_request_error(message, status_code, slug=None, product_id=None):
    if request.is_json:
        return jsonify(error=message), status_code
    from flask import flash, redirect, url_for
    flash(message, "error")
    destination = url_for("menu.public_menu", slug=slug)
    if product_id:
        destination += f"#produto-{product_id}"
    return redirect(destination)


@bp.post("/api/restaurantes/<slug>/produtos/<int:product_id>/avaliacoes")
def submit_product_review(slug, product_id):
    restaurant = Restaurant.query.filter_by(slug=slug).first_or_404()
    if not can_access_menu(restaurant):
        abort(404)
    product = restaurant_query(Product, restaurant.id).join(
        Category,
        (Product.category_id == Category.id) & (Product.restaurant_id == Category.restaurant_id),
    ).filter(
        Product.id == product_id,
        Product.is_active.is_(True),
        Category.is_active.is_(True),
    ).first()
    if not product:
        abort(404)
    payload = request.get_json(silent=True)
    payload = payload if isinstance(payload, dict) else request.form
    raw_rating = payload.get("rating")
    if isinstance(raw_rating, bool):
        rating = None
    elif isinstance(raw_rating, int):
        rating = raw_rating
    elif isinstance(raw_rating, str) and re.fullmatch(r"[1-5]", raw_rating.strip()):
        rating = int(raw_rating.strip())
    else:
        rating = None
    if rating is None or not 1 <= rating <= 5:
        return _review_request_error("Selecione uma nota entre 1 e 5 estrelas.", 400, slug, product_id)
    comment = payload.get("comment", "")
    if comment is None:
        comment = ""
    if not isinstance(comment, str):
        return _review_request_error("O comentário precisa ser um texto.", 400, slug, product_id)
    comment = comment.strip()
    if len(comment) > 500:
        return _review_request_error("O comentário pode ter no máximo 500 caracteres.", 400, slug, product_id)
    if "<" in comment or ">" in comment:
        return _review_request_error("Não inclua marcação HTML no comentário.", 400, slug, product_id)
    token = session.get("review_visitor_token")
    if not isinstance(token, str) or len(token) < 32:
        token = secrets.token_urlsafe(32)
        session["review_visitor_token"] = token
    token_hash = sha256(token.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    if ProductReview.query.filter_by(product_id=product.id, visitor_token_hash=token_hash).first():
        return _review_request_error("Este navegador já enviou uma avaliação para este produto.", 409, slug, product_id)
    recent_count = ProductReview.query.filter_by(visitor_token_hash=token_hash).filter(
        ProductReview.created_at >= now - timedelta(hours=1),
    ).count()
    if recent_count >= 20:
        return _review_request_error("Limite de avaliações atingido. Tente novamente mais tarde.", 429, slug, product_id)
    db.session.add(ProductReview(
        restaurant_id=restaurant.id,
        product_id=product.id,
        rating=rating,
        comment=comment,
        status="pending",
        visitor_token_hash=token_hash,
        created_at=now,
    ))
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return _review_request_error("Este navegador já enviou uma avaliação para este produto.", 409, slug, product_id)
    if request.is_json:
        return jsonify(ok=True, status="pending", message="Avaliação enviada para moderação."), 201
    from flask import flash, redirect, url_for
    flash("Sua avaliação foi recebida e ficará visível após a moderação.", "success")
    return redirect(url_for("menu.public_menu", slug=slug) + f"#produto-{product_id}")


_BOT_USER_AGENT_MARKERS = ("bot", "crawler", "spider", "headless", "preview", "facebookexternalhit")


def _likely_automated_request():
    user_agent = request.headers.get("User-Agent", "").lower()
    return not user_agent or any(marker in user_agent for marker in _BOT_USER_AGENT_MARKERS)


def _save_analytics_event(restaurant, event_type, *, product_id=None, category_id=None, dedupe_key=None):
    if _likely_automated_request():
        return False
    db.session.add(AnalyticsEvent(
        restaurant_id=restaurant.id, event_type=event_type,
        product_id=product_id, category_id=category_id, dedupe_key=dedupe_key,
    ))
    try:
        db.session.commit()
        return True
    except IntegrityError:
        db.session.rollback()
        return False
    except SQLAlchemyError as error:
        db.session.rollback()
        current_app.logger.warning(
            "analytics_event_unavailable restaurant_id=%s event_type=%s error_type=%s",
            restaurant.id, event_type, type(error).__name__,
        )
        return False


def _record_menu_view(restaurant):
    if _likely_automated_request():
        return
    visitor = session.get("menu_analytics_visitor")
    if not isinstance(visitor, str) or len(visitor) != 36:
        visitor = str(uuid.uuid4())
        session["menu_analytics_visitor"] = visitor
    # Count a menu visitor at most once per restaurant in each 30-minute window.
    window = int(datetime.now(timezone.utc).timestamp() // 1800)
    key = sha256(f"{visitor}:{restaurant.id}:{window}".encode()).hexdigest()
    _save_analytics_event(restaurant, "menu_view", dedupe_key=key)


@bp.post("/api/restaurantes/<slug>/analytics")
def record_menu_interaction(slug):
    restaurant = Restaurant.query.filter_by(slug=slug).first_or_404()
    if not can_access_menu(restaurant):
        abort(404)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error="Evento inválido."), 400
    event_type = payload.get("event_type")
    allowed = {"product_view", "category_view", "cart_add", "quote_started"}
    if not isinstance(event_type, str) or event_type not in allowed:
        return jsonify(error="Evento inválido."), 400
    try:
        event_key = str(uuid.UUID(str(payload.get("event_id", ""))))
    except (ValueError, TypeError, AttributeError):
        return jsonify(error="Evento inválido."), 400
    product_id = payload.get("product_id")
    category_id = payload.get("category_id")
    if event_type in {"product_view", "cart_add"}:
        product_id = _positive_id(product_id)
        product = restaurant_query(Product, restaurant.id).filter_by(
            id=product_id, is_active=True,
        ).first() if product_id else None
        if not product:
            return jsonify(error="Evento inválido."), 400
        category_id = product.category_id
    elif event_type == "category_view":
        category_id = _positive_id(category_id)
        category = restaurant_query(Category, restaurant.id).filter_by(
            id=category_id, is_active=True,
        ).first() if category_id else None
        if not category:
            return jsonify(error="Evento inválido."), 400
    else:
        product_id = category_id = None
    _save_analytics_event(
        restaurant, event_type, product_id=product_id,
        category_id=category_id, dedupe_key=event_key,
    )
    return jsonify(ok=True), 202


@bp.get("/api/restaurantes/<slug>/cidades/<int:city_id>/bairros")
def delivery_neighborhoods(slug, city_id):
    restaurant = Restaurant.query.filter_by(slug=slug).first_or_404()
    if not can_access_menu(restaurant) or not has_feature(restaurant, "delivery"):
        return jsonify(error="Cardápio não disponível."), 404
    city = restaurant_query(DeliveryCity, restaurant.id).filter_by(
        id=city_id,
    ).first()
    if not city:
        return jsonify(error="Entrega não disponível para esta cidade."), 404
    return jsonify(neighborhoods=[
        {"id": neighborhood.id, "name": neighborhood.name}
        for neighborhood in city.neighborhoods
    ])


@bp.post("/api/restaurantes/<slug>/pedidos")
def create_order(slug):
    restaurant = Restaurant.query.filter_by(slug=slug).first_or_404()
    if not can_access_menu(restaurant):
        abort(404)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error="Dados do pedido inválidos."), 400
    try:
        idempotency_key = str(uuid.UUID(str(payload.get("idempotency_key", ""))))
    except (ValueError, TypeError, AttributeError):
        return jsonify(error="Chave de envio inválida. Atualize a página e tente novamente."), 400
    existing_order = Order.query.filter_by(idempotency_key=idempotency_key).first()
    if existing_order:
        if existing_order.restaurant_id != restaurant.id:
            return jsonify(error="Chave de pedido inválida."), 409
        return _order_response(existing_order, restaurant)
    customer = str(payload.get("customer_name", "")).strip()[:120]
    phone = re.sub(r"\D", "", str(payload.get("customer_phone", "")))[:30]
    fulfillment = payload.get("fulfillment")
    payment_method = str(payload.get("payment_method", ""))[:30]
    if payment_method not in {"Pix", "Dinheiro", "Cartão de crédito", "Cartão de débito"}:
        return jsonify(error="Forma de pagamento inválida."), 400
    if fulfillment == "delivery" and payload.get("street"):
        street = str(payload.get("street", "")).strip()[:120]
        number = str(payload.get("number", "")).strip()[:20]
        complement = str(payload.get("complement", "")).strip()[:80]
        reference = str(payload.get("reference", "")).strip()[:80]
        if not street or not number:
            return jsonify(error="Informe a rua e o número para entrega."), 400
        address = ", ".join(part for part in (
            f"{street}, {number}" if street and number else street or number,
            complement, f"Referência: {reference}" if reference else "",
        ) if part)[:250]
    else:
        # Keep compatibility with integrations using the previous single field.
        address = str(payload.get("address", "")).strip()[:250]
    notes = str(payload.get("notes", "")).strip()[:500]
    if not customer or len(phone) < 10 or not payment_method:
        return jsonify(error="Dados do pedido inválidos."), 400
    if fulfillment == "delivery" and not address:
        return jsonify(error="Informe o endereço de entrega."), 400
    if not restaurant.phone:
        return jsonify(error="O restaurante ainda não configurou o WhatsApp."), 409
    price_quote, error = _calculate_quote(restaurant, payload)
    if error:
        return jsonify(error=error[0]), error[1]
    item_snapshots = price_quote["items"]
    subtotal = price_quote["subtotal_cents"]
    discount = price_quote["discount_cents"]
    delivery_fee = price_quote["delivery_fee_cents"]
    total = price_quote["total_cents"]
    coupon_id = price_quote.get("coupon_id")
    if coupon_id and not reserve_coupon_usage(coupon_id, restaurant.id):
        db.session.rollback()
        return jsonify(error="Limite do cupom atingido ou cupom desativado."), 409
    order = Order(
        restaurant_id=restaurant.id, customer_name=customer, customer_phone=phone,
        idempotency_key=idempotency_key,
        fulfillment=fulfillment, address=address, payment_method=payment_method,
        delivery_city=price_quote["delivery_city"],
        delivery_neighborhood=price_quote["delivery_neighborhood"],
        notes=notes, items_json=json.dumps(item_snapshots, ensure_ascii=False),
        subtotal_cents=subtotal, delivery_fee_cents=delivery_fee,
        discount_cents=discount, total_cents=total,
        coupon_id=coupon_id, coupon_code=price_quote.get("coupon_code", ""),
        coupon_use_reserved=bool(coupon_id),
    )
    db.session.add(order)
    try:
        db.session.flush()
        db.session.add(AuditLog(
            restaurant_id=restaurant.id,
            action="order.created",
            target_type="order",
            target_id=str(order.id),
            details_json=json.dumps({
                "item_count": len(item_snapshots),
                "delivery_fee_cents": delivery_fee,
                "total_cents": total,
            }, ensure_ascii=False),
        ))
        db.session.commit()
    except Exception:
        db.session.rollback()
        existing_order = Order.query.filter_by(idempotency_key=idempotency_key).first()
        if existing_order and existing_order.restaurant_id == restaurant.id:
            return _order_response(existing_order, restaurant)
        raise
    return _order_response(order, restaurant)


def _order_response(order, restaurant):
    item_snapshots = json.loads(order.items_json)
    customer = order.customer_name
    phone = order.customer_phone
    fulfillment = order.fulfillment
    address = order.address
    payment_method = order.payment_method
    notes = order.notes
    subtotal = order.subtotal_cents
    discount = order.discount_cents
    delivery_fee = order.delivery_fee_cents
    total = order.total_cents
    lines_text = [
        f"- {item['quantity']}x {item['product']} — R$ {_format_money(item['unit_price_cents'])}"
        + (f" (adicionais: {', '.join(item['addons'])})" if item["addons"] else "")
        + (f" | Combo inclui: {_combo_components_text(item)}" if item.get("combo_components") else "")
        + (f" | Promoção: {item['promotion_name']}" if item.get("promotion_name") else "")
        + (f" | Obs.: {item['note']}" if item["note"] else "")
        for item in item_snapshots
    ]
    message = (
        f"Olá! Gostaria de realizar o pedido #{order.id}.\n\nPedido:\n" + "\n".join(lines_text)
        + f"\n\nCliente: {customer}\nTelefone: {phone}"
        + (f"\nEndereço: {address}" if fulfillment == "delivery" else "\nRetirada no estabelecimento")
        + (
            f"\nBairro: {order.delivery_neighborhood} · {order.delivery_city}"
            if order.delivery_neighborhood and order.delivery_city else ""
        )
        + f"\nPagamento: {payment_method}"
        + (f"\nCupom: {order.coupon_code}" if order.coupon_code else "")
        + (f"\nAtendimento: {'Entrega' if fulfillment == 'delivery' else 'Retirada'}")
        + (f"\nObservações: {notes}" if notes else "")
        + f"\nSubtotal: R$ {_format_money(subtotal)}"
        + (f"\nDesconto: -R$ {_format_money(discount)}" if discount else "")
        + (f"\nEntrega: R$ {_format_money(delivery_fee)}" if delivery_fee else "")
        + f"\nTotal: R$ {_format_money(order.total_cents)}"
    )
    whatsapp_phone = re.sub(r"\D", "", restaurant.phone)
    return jsonify(order_id=order.id, status=order.status,
                   subtotal_cents=subtotal, discount_cents=discount,
                   delivery_fee_cents=delivery_fee, total_cents=total,
                   whatsapp_url=f"https://wa.me/{whatsapp_phone}?text={quote(message, safe='')}")


@bp.post("/api/restaurantes/<slug>/cotacao")
def quote_order(slug):
    restaurant = Restaurant.query.filter_by(slug=slug).first_or_404()
    if not can_access_menu(restaurant):
        abort(404)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error="Dados do pedido inválidos."), 400
    price_quote, error = _calculate_quote(restaurant, payload)
    if error:
        return jsonify(error=error[0]), error[1]
    return jsonify({key: value for key, value in price_quote.items() if key != "coupon_id"})


def _combo_components_text(item):
    return ", ".join(
        "{}x {}".format(part.get("quantity", 1), part.get("name", ""))
        for part in item.get("combo_components", [])
    )


def _calculate_quote(restaurant, payload):
    fulfillment = payload.get("fulfillment")
    lines = payload.get("items")
    if fulfillment not in ("delivery", "pickup") or not isinstance(lines, list) or not lines:
        return None, ("Dados do pedido inválidos.", 400)
    if fulfillment == "pickup" and not has_feature(restaurant, "pickup"):
        return None, ("Retirada não está disponível neste plano.", 403)
    if len(lines) > 50:
        return None, ("O pedido excede o limite de itens.", 400)
    delivery_city = None
    delivery_neighborhood = None
    delivery_fee = 0
    if fulfillment == "delivery" and has_feature(restaurant, "delivery"):
        city_id = _positive_id(payload.get("delivery_city_id"))
        if city_id is None:
            return None, ("Selecione uma cidade com entrega disponível.", 400)
        delivery_city = restaurant_query(
            DeliveryCity, restaurant.id,
        ).filter_by(id=city_id).first()
        if not delivery_city:
            return None, ("Entrega não disponível para a cidade selecionada.", 400)
        neighborhood_id = _positive_id(payload.get("delivery_neighborhood_id"))
        if neighborhood_id is None:
            return None, ("Selecione um bairro válido.", 400)
        delivery_neighborhood = restaurant_query(
            DeliveryNeighborhood, restaurant.id,
        ).filter(
            DeliveryNeighborhood.id == neighborhood_id,
            DeliveryNeighborhood.city_id == delivery_city.id,
        ).first()
        if not delivery_neighborhood:
            return None, ("Bairro inválido para a cidade selecionada.", 400)
        delivery_fee = (
            delivery_neighborhood.fee_cents
            if delivery_neighborhood.fee_cents is not None
            else delivery_city.default_fee_cents
        )
    item_snapshots = []
    eligible_lines = []
    subtotal = 0
    now = datetime.now(timezone.utc)
    promotions = active_promotions(restaurant.id, now)
    for line in lines:
        try:
            if line.get("combo_id") is not None and line.get("product_id") is not None:
                raise ValueError
            raw_id = line.get("combo_id") if line.get("combo_id") is not None else line.get("product_id")
            raw_quantity = line.get("quantity")
            if isinstance(raw_id, bool) or isinstance(raw_quantity, bool):
                raise ValueError
            item_id = int(raw_id)
            quantity = int(raw_quantity)
            if isinstance(raw_id, float) and not raw_id.is_integer():
                raise ValueError
            if isinstance(raw_quantity, float) and not raw_quantity.is_integer():
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            return None, ("Item inválido.", 400)
        is_combo = line.get("combo_id") is not None
        product = restaurant_query(Product, restaurant.id).filter_by(
            id=item_id if not is_combo else None, is_active=True, is_available=True,
        ).first() if not is_combo else None
        combo = restaurant_query(Combo, restaurant.id).filter_by(
            id=item_id, is_active=True, is_available=True,
        ).first() if is_combo else None
        if combo and not combo.available_for_order:
            combo = None
        if (not product and not combo) or quantity < 1 or quantity > 99:
            return None, ("Produto ou quantidade inválida.", 400)
        now = datetime.now(timezone.utc)
        if product and has_feature(restaurant, "availability_schedule") and (
            (product.available_from and _as_utc(product.available_from) > now)
            or (product.available_until and _as_utc(product.available_until) <= now)
        ):
            return None, (f"{product.name} não está disponível neste horário.", 400)
        addon_ids = line.get("addon_ids", []) if product else []
        if not isinstance(addon_ids, list) or len(addon_ids) > 20:
            return None, ("Adicionais inválidos.", 400)
        addons = []
        if any(isinstance(item, bool) for item in addon_ids):
            return None, ("Adicional inv\u00e1lido.", 400)
        if product and product.addon_groups and not has_feature(restaurant, "addons"):
            if any(group.is_active and group.min_choices for group in product.addon_groups):
                return None, ("Adicionais nÃ£o disponÃ­veis neste plano.", 403)
        if addon_ids:
            if not has_feature(restaurant, "addons"):
                return None, ("Adicionais não disponíveis neste plano.", 403)
            try:
                addon_ids = [int(item) for item in addon_ids]
            except (TypeError, ValueError):
                return None, ("Adicional inválido.", 400)
            if len(addon_ids) != len(set(addon_ids)):
                return None, ("Adicional duplicado.", 400)
            group_ids = [group.id for group in product.addon_groups if group.is_active]
            addons = restaurant_query(
                ProductAddon, restaurant.id,
            ).filter(
                or_(ProductAddon.product_id == product.id,
                    ProductAddon.group_id.in_(group_ids) if group_ids else false()),
                ProductAddon.id.in_(addon_ids),
                ProductAddon.is_active.is_(True),
            ).all()
            if len({addon.id for addon in addons}) != len(set(addon_ids)):
                return None, ("Adicional inválido.", 400)
        if product:
            for group in product.addon_groups:
                if not group.is_active:
                    continue
                chosen_count = sum(addon.group_id == group.id for addon in addons)
                if chosen_count < group.min_choices or chosen_count > group.max_choices:
                    return None, (f"Selecione entre {group.min_choices} e {group.max_choices} opções em {group.name}.", 400)
        base_price = product.price_cents if product else combo.price_cents
        unit_price, promotion = promotional_price(base_price, product.id if product else None, product.category_id if product else combo.category_id, promotions)
        unit = unit_price + sum(addon.price_cents for addon in addons)
        subtotal += unit * quantity
        if subtotal > 2_147_483_647:
            return None, ("O valor do pedido excede o limite permitido.", 400)
        item_snapshots.append({
            "product": product.name if product else combo.name, "quantity": quantity, "unit_price_cents": unit,
            "addons": [addon.name for addon in addons],
            "addon_details": [{"name": addon.name, "price_cents": addon.price_cents} for addon in addons],
            "base_unit_price_cents": base_price + sum(addon.price_cents for addon in addons),
            "promotion_name": promotion.name if promotion else "",
            "combo_components": ([{"name": item.product.name, "quantity": item.quantity} for item in combo.components] if combo else []),
            "note": str(line.get("note", "")).strip()[:250],
        })
        eligible_lines.append((unit * quantity, product.id if product else None, product.category_id if product else combo.category_id))
    coupon_code = str(payload.get("coupon_code", "")).strip().upper()
    discount = 0
    if coupon_code:
        if not has_feature(restaurant, "coupons"):
            return None, ("Cupons não disponíveis neste plano.", 403)
        coupon = restaurant_query(Coupon, restaurant.id).filter(
            func.lower(Coupon.code) == coupon_code.lower(), Coupon.is_active.is_(True),
        ).first()
        if not coupon or (coupon.starts_at and _as_utc(coupon.starts_at) > now) or (coupon.expires_at and _as_utc(coupon.expires_at) <= now):
            return None, ("Cupom inválido ou expirado.", 400)
        if coupon.max_uses is not None and coupon.uses_count >= coupon.max_uses:
            return None, ("Limite de utilizações do cupom atingido.", 400)
        if subtotal < coupon.minimum_order_cents:
            return None, ("Valor mínimo para o cupom não atingido.", 400)
        try:
            product_ids = set(json.loads(coupon.eligible_product_ids or "[]"))
            category_ids = set(json.loads(coupon.eligible_category_ids or "[]"))
        except (ValueError, TypeError):
            product_ids, category_ids = set(), set()
        targeted = product_ids or category_ids
        eligible = sum(amount for amount, product_id, category_id in eligible_lines
                       if not targeted or product_id in product_ids or category_id in category_ids)
        if not eligible:
            return None, ("Nenhum item do pedido participa do cupom.", 400)
        value = coupon.discount_value or coupon.discount_percent
        discount = eligible * value // 100 if coupon.discount_type == "percent" else min(value, eligible)
    total = max(0, subtotal - discount + delivery_fee)
    if total > 2_147_483_647:
        return None, ("O valor do pedido excede o limite permitido.", 400)
    return {
        "items": item_snapshots,
        "subtotal_cents": subtotal,
        "discount_cents": discount,
        "coupon_id": coupon.id if coupon_code and coupon else None,
        "coupon_code": coupon.code if coupon_code and coupon else "",
        "coupon_name": (coupon.name or coupon.code) if coupon_code and coupon else "",
        "delivery_fee_cents": delivery_fee,
        "total_cents": total,
        "delivery_city": delivery_city.name if delivery_city else None,
        "delivery_neighborhood": (
            delivery_neighborhood.name if delivery_neighborhood else None
        ),
    }, None


def _positive_id(value):
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (OverflowError, TypeError, ValueError):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    return parsed if 0 < parsed <= 2_147_483_647 else None


def _as_utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _format_money(cents):
    whole, fraction = divmod(cents, 100)
    return f"{whole:,}".replace(",", ".") + f",{fraction:02d}"
