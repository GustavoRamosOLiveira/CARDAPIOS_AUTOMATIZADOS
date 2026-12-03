import json
import re
import uuid
from datetime import datetime, timezone
from urllib.parse import quote

from flask import Blueprint, abort, current_app, g, jsonify, render_template, request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .extensions import db
from .models import (
    AuditLog,
    Category,
    Coupon,
    DeliveryCity,
    DeliveryNeighborhood,
    Order,
    Product,
    ProductAddon,
    Restaurant,
)
from .models import Plan
from .permissions import can_access_menu, has_feature
from .themes import normalize_theme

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
    return render_template("home.html", plans=plans)


@bp.get("/como-funciona")
def presentation():
    return render_template("presentation.html")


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
    categories = Category.query.filter_by(restaurant_id=restaurant.id, is_active=True).order_by(Category.sort_order).all()
    products = Product.query.filter_by(restaurant_id=restaurant.id, is_active=True).all()
    now = datetime.now(timezone.utc)
    if has_feature(restaurant, "availability_schedule"):
        products = [product for product in products if not (
            (product.available_from and _as_utc(product.available_from) > now)
            or (product.available_until and _as_utc(product.available_until) <= now)
        )]
    theme = normalize_theme(json.loads(restaurant.theme_json or "{}"))
    delivery_cities = (
        DeliveryCity.query.filter_by(restaurant_id=restaurant.id).order_by(
            DeliveryCity.name,
        ).all()
        if has_feature(restaurant, "delivery") else []
    )
    return render_template("menu.html", restaurant=restaurant, categories=categories,
                           products=products, theme=theme,
                           delivery_cities=delivery_cities, has_feature=has_feature)


@bp.get("/api/restaurantes/<slug>/cidades/<int:city_id>/bairros")
def delivery_neighborhoods(slug, city_id):
    restaurant = Restaurant.query.filter_by(slug=slug).first_or_404()
    if not can_access_menu(restaurant) or not has_feature(restaurant, "delivery"):
        return jsonify(error="Cardápio não disponível."), 404
    city = DeliveryCity.query.filter_by(
        id=city_id, restaurant_id=restaurant.id,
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
    order = Order(
        restaurant_id=restaurant.id, customer_name=customer, customer_phone=phone,
        idempotency_key=idempotency_key,
        fulfillment=fulfillment, address=address, payment_method=payment_method,
        delivery_city=price_quote["delivery_city"],
        delivery_neighborhood=price_quote["delivery_neighborhood"],
        notes=notes, items_json=json.dumps(item_snapshots, ensure_ascii=False),
        subtotal_cents=subtotal, delivery_fee_cents=delivery_fee,
        discount_cents=discount, total_cents=total,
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
        + (f" | Obs.: {item['note']}" if item["note"] else "")
        for item in item_snapshots
    ]
    message = (
        f"Olá! Novo pedido #{order.id}\n\n" + "\n".join(lines_text)
        + f"\n\nCliente: {customer}\nTelefone: {phone}"
        + (f"\nEndereço: {address}" if fulfillment == "delivery" else "\nRetirada no estabelecimento")
        + (
            f"\nBairro: {order.delivery_neighborhood} · {order.delivery_city}"
            if order.delivery_neighborhood and order.delivery_city else ""
        )
        + f"\nPagamento: {payment_method}"
        + (f"\nObservações: {notes}" if notes else "")
        + f"\nSubtotal: R$ {_format_money(subtotal)}"
        + (f"\nDesconto: -R$ {_format_money(discount)}" if discount else "")
        + (f"\nEntrega: R$ {_format_money(delivery_fee)}" if delivery_fee else "")
        + f"\nTotal: R$ {_format_money(order.total_cents)}"
    )
    return jsonify(order_id=order.id, total_cents=total,
                   whatsapp_url=f"https://wa.me/{restaurant.phone}?text={quote(message)}")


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
    return jsonify({key: value for key, value in price_quote.items() if key != "items"})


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
        delivery_city = DeliveryCity.query.filter_by(
            id=city_id, restaurant_id=restaurant.id,
        ).first()
        if not delivery_city:
            return None, ("Entrega não disponível para a cidade selecionada.", 400)
        neighborhood_id = _positive_id(payload.get("delivery_neighborhood_id"))
        if neighborhood_id is None:
            return None, ("Selecione um bairro válido.", 400)
        delivery_neighborhood = DeliveryNeighborhood.query.filter_by(
            id=neighborhood_id, city_id=delivery_city.id,
        ).first()
        if not delivery_neighborhood:
            return None, ("Bairro inválido para a cidade selecionada.", 400)
        delivery_fee = (
            delivery_neighborhood.fee_cents
            if delivery_neighborhood.fee_cents is not None
            else delivery_city.default_fee_cents
        )
    item_snapshots = []
    subtotal = 0
    for line in lines:
        try:
            raw_product_id = line.get("product_id")
            raw_quantity = line.get("quantity")
            if isinstance(raw_product_id, bool) or isinstance(raw_quantity, bool):
                raise ValueError
            product_id = int(raw_product_id)
            quantity = int(raw_quantity)
            if isinstance(raw_product_id, float) and not raw_product_id.is_integer():
                raise ValueError
            if isinstance(raw_quantity, float) and not raw_quantity.is_integer():
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            return None, ("Item inválido.", 400)
        product = Product.query.filter_by(
            id=product_id, restaurant_id=restaurant.id, is_active=True,
        ).first()
        if not product or quantity < 1 or quantity > 99:
            return None, ("Produto ou quantidade inválida.", 400)
        now = datetime.now(timezone.utc)
        if has_feature(restaurant, "availability_schedule") and (
            (product.available_from and _as_utc(product.available_from) > now)
            or (product.available_until and _as_utc(product.available_until) <= now)
        ):
            return None, (f"{product.name} não está disponível neste horário.", 400)
        addon_ids = line.get("addon_ids", [])
        if not isinstance(addon_ids, list) or len(addon_ids) > 20:
            return None, ("Adicionais inválidos.", 400)
        addons = []
        if addon_ids:
            if not has_feature(restaurant, "addons"):
                return None, ("Adicionais não disponíveis neste plano.", 403)
            try:
                addon_ids = [int(item) for item in addon_ids]
            except (TypeError, ValueError):
                return None, ("Adicional inválido.", 400)
            addons = ProductAddon.query.filter(
                ProductAddon.product_id == product.id,
                ProductAddon.id.in_(addon_ids),
                ProductAddon.is_active.is_(True),
            ).all()
            if len({addon.id for addon in addons}) != len(set(addon_ids)):
                return None, ("Adicional inválido.", 400)
        unit = product.price_cents + sum(addon.price_cents for addon in addons)
        subtotal += unit * quantity
        if subtotal > 2_147_483_647:
            return None, ("O valor do pedido excede o limite permitido.", 400)
        item_snapshots.append({
            "product": product.name, "quantity": quantity, "unit_price_cents": unit,
            "addons": [addon.name for addon in addons],
            "note": str(line.get("note", "")).strip()[:250],
        })
    coupon_code = str(payload.get("coupon_code", "")).strip().upper()
    discount = 0
    if coupon_code:
        if not has_feature(restaurant, "coupons"):
            return None, ("Cupons não disponíveis neste plano.", 403)
        coupon = Coupon.query.filter_by(restaurant_id=restaurant.id, code=coupon_code, is_active=True).first()
        if not coupon or (coupon.expires_at and _as_utc(coupon.expires_at) <= datetime.now(timezone.utc)):
            return None, ("Cupom inválido ou expirado.", 400)
        discount = subtotal * coupon.discount_percent // 100
    total = max(0, subtotal - discount + delivery_fee)
    if total > 2_147_483_647:
        return None, ("O valor do pedido excede o limite permitido.", 400)
    return {
        "items": item_snapshots,
        "subtotal_cents": subtotal,
        "discount_cents": discount,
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
