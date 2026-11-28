import json
import re
import unicodedata

from .extensions import db
from .models import Plan, Restaurant
from .plan_prices import PLAN_PRICES_CENTS


def slugify(value):
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "-", value).strip("-")


def seed_initial_data(app):
    definitions = [
        ("basic", "Básico", PLAN_PRICES_CENTS["basic"], 30, 5, {
            "preset_themes": True, "custom_colors": False, "addons": False,
            "delivery": False, "pickup": False, "qr_code": False,
            "basic_reports": False, "coupons": False, "banners": False,
            "featured_products": False, "advanced_reports": False,
            "availability_schedule": False, "advanced_customization": False,
        }),
        ("professional", "Profissional", PLAN_PRICES_CENTS["professional"], None, None, {
            "preset_themes": True, "custom_colors": True, "addons": True,
            "delivery": True, "pickup": True, "qr_code": True,
            "basic_reports": True, "coupons": False, "banners": False,
            "featured_products": False, "advanced_reports": False,
            "availability_schedule": False, "advanced_customization": False,
        }),
        ("premium", "Premium", PLAN_PRICES_CENTS["premium"], None, None, {
            "preset_themes": True, "custom_colors": True, "addons": True,
            "delivery": True, "pickup": True, "qr_code": True,
            "basic_reports": True, "coupons": True, "banners": True,
            "featured_products": True, "advanced_reports": True,
            "availability_schedule": True, "advanced_customization": True,
        }),
    ]
    for slug, name, price, products, categories, features in definitions:
        plan = Plan.query.filter_by(slug=slug).first()
        if not plan:
            db.session.add(Plan(
                slug=slug, name=name, price_cents=price, product_limit=products,
                category_limit=categories, features_json=json.dumps(features),
            ))
    db.session.flush()
    courtesy = Restaurant.query.filter_by(slug="restaurante-demo").first()
    if not courtesy:
        premium = Plan.query.filter_by(slug="premium").one()
        db.session.add(Restaurant(
            name="Restaurante de Demonstração", slug="restaurante-demo", plan_id=premium.id,
            access_override="free", courtesy=True, is_active=True,
        ))

    db.session.commit()
