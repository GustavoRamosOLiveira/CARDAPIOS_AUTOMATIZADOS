from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import abort, render_template
from flask_login import current_user, login_required

from .models import Plan


def plan_features(restaurant):
    if not restaurant or not restaurant.plan:
        return {}
    return restaurant.plan.features


def has_feature(restaurant, feature):
    return bool(plan_features(restaurant).get(feature, False))


def can_access_menu(restaurant):
    if not restaurant or not restaurant.is_active or restaurant.access_override == "blocked":
        return False
    if restaurant.access_override == "free":
        return True
    if is_trial_active(restaurant):
        return True
    active = next(
        (sub for sub in sorted(restaurant.subscriptions, key=lambda item: item.created_at, reverse=True)
         if sub.plan_id == restaurant.plan_id),
        None,
    )
    if not active or active.status != "authorized":
        return False
    latest_approval = max(
        (
            _as_utc(payment.approved_at)
            for payment in restaurant.payments
            if payment.status == "approved"
            and payment.subscription_id == active.id
            and payment.currency == "BRL"
            and payment.amount_cents == active.amount_cents
            and payment.approved_at
        ),
        default=None,
    )
    return bool(latest_approval and datetime.now(timezone.utc) <= latest_approval + timedelta(days=35))


def is_trial_active(restaurant, now=None):
    if not restaurant or not restaurant.plan or restaurant.plan.slug != "premium":
        return False
    if not restaurant.trial_started_at or not restaurant.trial_ends_at:
        return False
    now = now or datetime.now(timezone.utc)
    now = _as_utc(now)
    starts_at = _as_utc(restaurant.trial_started_at)
    ends_at = _as_utc(restaurant.trial_ends_at)
    return starts_at <= now < ends_at


def _as_utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def require_superadmin(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not current_user.is_superadmin:
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def require_restaurant(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if current_user.is_superadmin or not current_user.restaurant_id or not current_user.restaurant:
            abort(403)
        if not current_user.restaurant.is_active:
            abort(403)
        if current_user.restaurant.access_override == "blocked":
            return render_template(
                "service_unavailable.html",
                blocked_panel=True,
            ), 403
        return view(*args, **kwargs)
    return wrapped


def require_feature(feature):
    def decorator(view):
        @wraps(view)
        @require_restaurant
        def wrapped(*args, **kwargs):
            if not has_feature(current_user.restaurant, feature):
                abort(403, description="Este recurso não está incluído no plano atual.")
            return view(*args, **kwargs)
        return wrapped
    return decorator


def get_active_plan(slug):
    return Plan.query.filter_by(slug=slug, is_active=True).first()
