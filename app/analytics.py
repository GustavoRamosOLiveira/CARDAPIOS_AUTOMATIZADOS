"""Tenant-scoped, database-aggregated public menu statistics."""
from datetime import datetime, time, timedelta, timezone

from sqlalchemy import func

from .extensions import db
from .models import AnalyticsEvent, Category, Combo, Product


def _utc_day_start(day):
    return datetime.combine(day, time.min, tzinfo=timezone.utc)


def dashboard_stats(restaurant_id, days=7, now=None):
    days = 30 if days == 30 else 7
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).date()
    start_day = today - timedelta(days=days - 1)
    end = now.astimezone(timezone.utc)
    start = _utc_day_start(start_day)
    previous_start = start - timedelta(days=days)
    previous_end = start

    events = AnalyticsEvent.query.filter_by(restaurant_id=restaurant_id)
    total_views = events.filter_by(event_type="menu_view").count()
    recent_views = events.filter(
        AnalyticsEvent.event_type == "menu_view",
        AnalyticsEvent.created_at >= start,
        AnalyticsEvent.created_at <= end,
    ).count()
    previous_views = events.filter(
        AnalyticsEvent.event_type == "menu_view",
        AnalyticsEvent.created_at >= previous_start,
        AnalyticsEvent.created_at < previous_end,
    ).count()
    comparison = None if previous_views == 0 else round(
        (recent_views - previous_views) * 100 / previous_views, 1,
    )

    day_expression = func.date(AnalyticsEvent.created_at)
    daily_rows = db.session.query(
        day_expression, func.count(AnalyticsEvent.id),
    ).filter(
        AnalyticsEvent.restaurant_id == restaurant_id,
        AnalyticsEvent.event_type == "menu_view",
        AnalyticsEvent.created_at >= start,
        AnalyticsEvent.created_at <= end,
    ).group_by(day_expression).all()
    daily_map = {str(day): count for day, count in daily_rows}
    daily = [
        {"date": (start_day + timedelta(days=i)).isoformat(),
         "label": (start_day + timedelta(days=i)).strftime("%d/%m"),
         "views": daily_map.get((start_day + timedelta(days=i)).isoformat(), 0)}
        for i in range(days)
    ]

    product_count = Product.query.filter_by(restaurant_id=restaurant_id).count()
    available_count = Product.query.filter_by(
        restaurant_id=restaurant_id, is_active=True, is_available=True,
    ).count()
    sold_out_count = Product.query.filter_by(
        restaurant_id=restaurant_id, is_active=True, is_available=False,
    ).count()
    combo_count = Combo.query.filter_by(restaurant_id=restaurant_id).count()

    def ranking(event_type, column, model, limit=10):
        image_column = getattr(model, "image_url", None)
        selected = [model.id, model.name, func.count(AnalyticsEvent.id).label("events")]
        group_fields = [model.id, model.name]
        if image_column is not None:
            selected.insert(2, image_column)
            group_fields.append(image_column)
        rows = db.session.query(
            *selected,
        ).join(AnalyticsEvent, column == model.id).filter(
            AnalyticsEvent.restaurant_id == restaurant_id,
            AnalyticsEvent.event_type == event_type,
            AnalyticsEvent.created_at >= start,
            AnalyticsEvent.created_at <= end,
            model.restaurant_id == restaurant_id,
        ).group_by(*group_fields).order_by(
            func.count(AnalyticsEvent.id).desc(), model.name,
        ).limit(limit).all()
        total = events.filter(
            AnalyticsEvent.event_type == event_type,
            AnalyticsEvent.created_at >= start,
            AnalyticsEvent.created_at <= end,
        ).count()
        return [{
            "id": row.id, "name": row.name,
            "image_url": getattr(row, "image_url", ""),
            "events": row.events,
            "share": round(row.events * 100 / total, 1) if total else 0,
        } for row in rows]

    return {
        "days": days, "total_views": total_views,
        "recent_views": recent_views, "previous_views": previous_views,
        "comparison_percent": comparison, "daily": daily,
        "product_count": product_count, "available_count": available_count,
        "sold_out_count": sold_out_count, "catalog_count": product_count + combo_count,
        "combo_count": combo_count,
        "product_views": ranking("product_view", AnalyticsEvent.product_id, Product),
        "cart_adds": ranking("cart_add", AnalyticsEvent.product_id, Product),
        "categories": ranking("category_view", AnalyticsEvent.category_id, Category),
    }
