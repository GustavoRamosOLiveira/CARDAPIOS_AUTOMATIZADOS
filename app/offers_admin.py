import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for
from .extensions import db
from .models import Category, Coupon, Product, Promotion, PromotionBanner
from .permissions import get_current_restaurant, has_feature, require_feature, require_restaurant, restaurant_query, restaurant_record_or_404

bp = Blueprint("offers_admin", __name__)

def dt(name, required=False):
    raw = request.form.get(name, "").strip()
    if not raw:
        if required: abort(400)
        return None
    try:
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo: abort(400)
        return parsed.replace(tzinfo=ZoneInfo("America/Sao_Paulo")).astimezone(timezone.utc)
    except ValueError:
        abort(400)

def cents(name):
    try:
        value = Decimal(request.form.get(name, "").replace(",", "."))
        result = int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return result if value.is_finite() and 0 <= result <= 2147483647 else None
    except (ValueError, InvalidOperation, TypeError): return None

def page():
    r = get_current_restaurant()
    coupons = restaurant_query(Coupon, r.id).order_by(Coupon.id.desc()).all()
    now = datetime.now(timezone.utc)
    def as_utc(value):
        return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value.astimezone(timezone.utc) if value else None
    coupon_states = {}
    for coupon in coupons:
        start, end = as_utc(coupon.starts_at), as_utc(coupon.expires_at)
        coupon_states[coupon.id] = (
            "Inativo" if not coupon.is_active else "Expirado" if end and end <= now
            else "Programado" if start and start > now else "Ativo"
        )
    scopes = {}
    for coupon in coupons:
        try:
            scopes[coupon.id] = (set(json.loads(coupon.eligible_product_ids or "[]")), set(json.loads(coupon.eligible_category_ids or "[]")))
        except (ValueError, TypeError):
            scopes[coupon.id] = (set(), set())
    return render_template("promotions.html", restaurant=r,
        coupons=coupons, coupon_scopes=scopes, coupon_states=coupon_states,
        promotions=restaurant_query(Promotion, r.id).order_by(Promotion.starts_at.desc()).all(),
        banners=restaurant_query(PromotionBanner, r.id).order_by(PromotionBanner.sort_order, PromotionBanner.id).all(),
        products=restaurant_query(Product, r.id).filter_by(is_active=True).order_by(Product.name).all(),
        categories=restaurant_query(Category, r.id).filter_by(is_active=True).order_by(Category.name).all(),
        features=r.plan.features if r.plan else {})

@bp.get("/promocoes")
@require_restaurant
def promotions_page(): return page()

def save_coupon(coupon=None):
    r = get_current_restaurant()
    code = request.form.get("code", "").strip().upper()
    kind = request.form.get("discount_type", "percent")
    value = request.form.get("discount_value", type=int) if kind == "percent" else cents("discount_value")
    minimum = cents("minimum_order")
    starts, ends = dt("starts_at"), dt("expires_at")
    try:
        max_uses = int(request.form["max_uses"]) if request.form.get("max_uses", "").strip() else None
        pids = sorted({int(x) for x in request.form.getlist("product_ids")})
        cids = sorted({int(x) for x in request.form.getlist("category_ids")})
    except ValueError: abort(400)
    products = restaurant_query(Product, r.id).filter(Product.id.in_(pids)).all() if pids else []
    categories = restaurant_query(Category, r.id).filter(Category.id.in_(cids)).all() if cids else []
    duplicate = restaurant_query(Coupon, r.id).filter(db.func.lower(Coupon.code) == code.lower())
    if coupon: duplicate = duplicate.filter(Coupon.id != coupon.id)
    if (not re.fullmatch(r"[A-Z0-9_-]{3,40}", code) or duplicate.first() or kind not in ("percent", "fixed")
        or minimum is None or (starts and ends and ends <= starts) or (max_uses is not None and max_uses < 1)
        or len(products) != len(pids) or len(categories) != len(cids)
        or (kind == "percent" and (not isinstance(value, int) or not 1 <= value <= 90))
        or (kind == "fixed" and (not isinstance(value, int) or value <= 0))): abort(400)
    coupon = coupon or Coupon(restaurant_id=r.id)
    coupon.code, coupon.name = code, request.form.get("name", "").strip()[:100] or code
    coupon.description = request.form.get("description", "").strip()[:300]
    coupon.discount_type, coupon.discount_value = kind, value
    coupon.discount_percent = value if kind == "percent" else 0
    coupon.minimum_order_cents, coupon.starts_at, coupon.expires_at = minimum, starts, ends
    coupon.max_uses = max_uses
    coupon.eligible_product_ids, coupon.eligible_category_ids = json.dumps(pids), json.dumps(cids)
    if not coupon.id: db.session.add(coupon)
    db.session.commit()
    return redirect(url_for("offers_admin.promotions_page"))

@bp.post("/cupons/novo")
@require_feature("coupons")
def create_coupon(): return save_coupon()

@bp.post("/cupons/<int:coupon_id>/editar")
@require_feature("coupons")
def edit_coupon(coupon_id): return save_coupon(restaurant_record_or_404(Coupon, coupon_id))

@bp.post("/cupons/<int:coupon_id>/alternar")
@require_feature("coupons")
def toggle_coupon(coupon_id):
    c = restaurant_record_or_404(Coupon, coupon_id); c.is_active = not c.is_active
    db.session.commit(); return redirect(url_for("offers_admin.promotions_page"))

@bp.post("/promocoes")
@require_restaurant
def create_promotion():
    r = get_current_restaurant()
    pid, cid = request.form.get("product_id", type=int), request.form.get("category_id", type=int)
    p = restaurant_query(Product, r.id).filter_by(id=pid, is_active=True).first() if pid else None
    c = restaurant_query(Category, r.id).filter_by(id=cid, is_active=True).first() if cid else None
    kind = request.form.get("discount_type")
    value = request.form.get("discount_value", type=int) if kind == "percent" else cents("discount_value")
    start, end = dt("starts_at", True), dt("ends_at", True)
    name = request.form.get("name", "").strip()[:100]
    if not name or bool(p) == bool(c) or (pid and not p) or (cid and not c) or kind not in ("percent", "fixed_price") or not isinstance(value, int) or value <= 0 or (kind == "percent" and value > 90) or (kind == "fixed_price" and (not p or value >= p.price_cents)) or end <= start: abort(400)
    db.session.add(Promotion(restaurant_id=r.id, name=name, description=request.form.get("description", "").strip()[:300], product_id=p.id if p else None, category_id=c.id if c else None, discount_type=kind, discount_value=value, starts_at=start, ends_at=end))
    db.session.commit(); return redirect(url_for("offers_admin.promotions_page"))

@bp.post("/promocoes/<int:promotion_id>/alternar")
@require_restaurant
def toggle_promotion(promotion_id):
    x = restaurant_record_or_404(Promotion, promotion_id); x.is_active = not x.is_active
    db.session.commit(); return redirect(url_for("offers_admin.promotions_page"))

@bp.post("/banners")
@require_feature("banners")
def create_banner():
    r = get_current_restaurant(); title = request.form.get("title", "").strip()[:120]
    image = request.form.get("image_url", "").strip()[:500]; action = request.form.get("action_url", "").strip()[:500]
    parsed_image, parsed_action = urlparse(image), urlparse(action)
    safe_image = (parsed_image.scheme == "https" and bool(parsed_image.netloc)) or (not parsed_image.scheme and image.startswith("/") and not image.startswith("//"))
    safe_action = not action or (action.startswith("/") and not action.startswith("//")) or (parsed_action.scheme == "https" and bool(parsed_action.netloc))
    start, end = dt("starts_at"), dt("ends_at")
    if not title or not safe_image or not safe_action or (start and end and end <= start): abort(400)
    db.session.add(PromotionBanner(restaurant_id=r.id, title=title, description=request.form.get("description", "").strip()[:300], image_url=image, action_url=action, starts_at=start, ends_at=end, sort_order=request.form.get("sort_order", type=int) or 0))
    db.session.commit(); return redirect(url_for("offers_admin.promotions_page"))

@bp.post("/banners/<int:banner_id>/alternar")
@require_feature("banners")
def toggle_banner(banner_id):
    b = restaurant_record_or_404(PromotionBanner, banner_id); b.is_active = not b.is_active
    db.session.commit(); return redirect(url_for("offers_admin.promotions_page"))

