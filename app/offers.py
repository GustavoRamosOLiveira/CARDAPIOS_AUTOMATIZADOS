"""Safe lookup and calculation helpers for scheduled product offers."""
from datetime import datetime, timezone

from .models import Promotion


def active_promotions(restaurant_id, now=None):
    now = now or datetime.now(timezone.utc)
    return Promotion.query.filter(
        Promotion.restaurant_id == restaurant_id,
        Promotion.is_active.is_(True),
        Promotion.starts_at <= now,
        Promotion.ends_at > now,
    ).order_by(Promotion.id).all()


def promotional_price(base_price_cents, product_id, category_id, promotions):
    eligible = [promotion for promotion in promotions if (
        promotion.product_id == product_id
        or (promotion.category_id is not None and promotion.category_id == category_id)
    )]
    options = []
    for promotion in eligible:
        if promotion.discount_type == "percent":
            candidate = base_price_cents * (100 - promotion.discount_value) // 100
        else:
            candidate = promotion.discount_value
        if 0 < candidate < base_price_cents:
            options.append((candidate, promotion))
    return min(options, key=lambda option: (option[0], option[1].id)) if options else (base_price_cents, None)
