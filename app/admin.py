import json
import re
from datetime import timedelta
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from .extensions import db
from .models import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    AuditLog,
    Payment,
    Plan,
    Restaurant,
    Subscription,
    User,
    utcnow,
)
from .permissions import can_access_menu, is_trial_active, require_superadmin
from .seed import slugify

bp = Blueprint("admin", __name__)


def audit(action, target_type, target_id, details=None):
    from flask_login import current_user

    db.session.add(AuditLog(
        actor_id=current_user.id,
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        details_json=json.dumps(details or {}, ensure_ascii=False),
    ))


@bp.get("/")
@require_superadmin
def dashboard():
    restaurants = Restaurant.query.order_by(Restaurant.name).all()
    plans = sorted(
        Plan.query.all(),
        key=lambda plan: (
            plan.official_price_cents is None,
            plan.official_price_cents or 0,
        ),
    )
    access = {restaurant.id: can_access_menu(restaurant) for restaurant in restaurants}
    counts = {
        "partners": Restaurant.query.count(),
        "active": Restaurant.query.filter_by(is_active=True).count(),
        "blocked": Restaurant.query.filter_by(access_override="blocked").count(),
        "delinquent": sum(
            1 for restaurant in restaurants
            if restaurant.is_active and restaurant.access_override is None and not can_access_menu(restaurant)
        ),
        "revenue": db.session.query(db.func.sum(Payment.amount_cents)).filter_by(status="approved").scalar() or 0,
    }
    return render_template("admin.html", restaurants=restaurants, plans=plans,
                           counts=counts, menu_access=access,
                           trial_access={restaurant.id: is_trial_active(restaurant) for restaurant in restaurants})


@bp.post("/restaurantes")
@require_superadmin
def create_restaurant():
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    phone = re.sub(r"\D", "", request.form.get("phone", ""))[:30]
    plan = Plan.query.filter_by(slug=request.form.get("plan"), is_active=True).first()
    slug = slugify(request.form.get("slug", "") or name)[:80]
    if not name or not slug or not plan or not _valid_email(email) or not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH or (phone and len(phone) < 10):
        flash(f"Informe nome, plano, e-mail e senha com pelo menos {MIN_PASSWORD_LENGTH} caracteres.", "error")
        return redirect(url_for("admin.dashboard"))
    if Restaurant.query.filter_by(slug=slug).first() or User.query.filter_by(email=email).first():
        flash("O link ou e-mail já está cadastrado.", "error")
        return redirect(url_for("admin.dashboard"))
    restaurant = Restaurant(name=name, slug=slug, phone=phone, contact_email=email, plan_id=plan.id,
                            access_override="free" if request.form.get("courtesy") == "yes" else None,
                            courtesy=request.form.get("courtesy") == "yes")
    if plan.slug == "premium" and not restaurant.courtesy:
        restaurant.trial_started_at = utcnow()
        restaurant.trial_ends_at = restaurant.trial_started_at + timedelta(days=2)
    db.session.add(restaurant)
    db.session.flush()
    db.session.add(User(email=email, password=password, role="restaurant", restaurant_id=restaurant.id))
    audit("restaurant.created", "restaurant", restaurant.id, {
        "slug": slug,
        "plan": plan.slug,
        "trial_started_at": restaurant.trial_started_at.isoformat() if restaurant.trial_started_at else None,
        "trial_ends_at": restaurant.trial_ends_at.isoformat() if restaurant.trial_ends_at else None,
    })
    db.session.commit()
    flash("Restaurante e conta de acesso criados.", "success")
    return redirect(url_for("admin.dashboard"))


@bp.post("/restaurantes/<int:restaurant_id>")
@require_superadmin
def update_restaurant(restaurant_id):
    restaurant = db.get_or_404(Restaurant, restaurant_id)
    plan = Plan.query.filter_by(slug=request.form.get("plan"), is_active=True).first()
    override = request.form.get("access_override", "")
    if not plan or override not in ("", "free", "blocked"):
        abort(400)
    name = request.form.get("name", "").strip()
    slug = slugify(request.form.get("slug", "") or name)[:80]
    phone = re.sub(r"\D", "", request.form.get("phone", ""))[:30]
    if not name or not slug or (phone and len(phone) < 10):
        abort(400)
    collision = Restaurant.query.filter(Restaurant.slug == slug, Restaurant.id != restaurant.id).first()
    if collision:
        flash("Esse link já está em uso.", "error")
        return redirect(url_for("admin.dashboard"))
    if plan.product_limit is not None and len(restaurant.products) > plan.product_limit:
        flash("O restaurante excede o limite de produtos do plano escolhido.", "error")
        return redirect(url_for("admin.dashboard"))
    if plan.category_limit is not None and len(restaurant.categories) > plan.category_limit:
        flash("O restaurante excede o limite de categorias do plano escolhido.", "error")
        return redirect(url_for("admin.dashboard"))
    restaurant.name = name
    restaurant.slug = slug
    restaurant.phone = phone
    restaurant.plan_id = plan.id
    restaurant.access_override = override or None
    restaurant.courtesy = override == "free"
    restaurant.is_active = request.form.get("is_active") == "yes"
    audit("restaurant.updated", "restaurant", restaurant.id, {
        "name": name, "slug": slug, "plan": plan.slug,
        "access_override": restaurant.access_override, "is_active": restaurant.is_active,
    })
    db.session.commit()
    flash("Restaurante atualizado.", "success")
    return redirect(url_for("admin.dashboard"))


@bp.post("/restaurantes/<int:restaurant_id>/excluir")
@require_superadmin
def delete_restaurant(restaurant_id):
    restaurant = db.get_or_404(Restaurant, restaurant_id)
    if restaurant.slug == "restaurante-demo":
        flash("O restaurante de demonstração não pode ser excluído; desative-o se necessário.", "error")
        return redirect(url_for("admin.dashboard"))
    audit("restaurant.archived", "restaurant", restaurant.id, {"name": restaurant.name})
    restaurant.is_active = False
    restaurant.access_override = "blocked"
    db.session.commit()
    flash("Restaurante desativado; os históricos foram preservados.", "success")
    return redirect(url_for("admin.dashboard"))


@bp.post("/restaurantes/<int:restaurant_id>/acesso")
@require_superadmin
def manage_restaurant_access(restaurant_id):
    restaurant = db.get_or_404(Restaurant, restaurant_id)
    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    if not _valid_email(email) or not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        flash(f"Informe e-mail e senha com pelo menos {MIN_PASSWORD_LENGTH} caracteres.", "error")
        return redirect(url_for("admin.dashboard"))
    user = User.query.filter_by(restaurant_id=restaurant.id).first()
    other_user = User.query.filter_by(email=email).first()
    if other_user and other_user.id != (user.id if user else None):
        flash("Esse e-mail já pertence a outra conta.", "error")
        return redirect(url_for("admin.dashboard"))
    if user:
        user.email = email
        user.set_password(password)
        user.is_active = True
    else:
        db.session.add(User(email=email, password=password, role="restaurant", restaurant_id=restaurant.id))
    restaurant.contact_email = email
    audit("restaurant.access.updated", "restaurant", restaurant.id, {"email": email})
    db.session.commit()
    flash("Acesso do restaurante configurado.", "success")
    return redirect(url_for("admin.dashboard"))


@bp.post("/planos/<int:plan_id>")
@require_superadmin
def update_plan(plan_id):
    plan = db.get_or_404(Plan, plan_id)
    if "price" in request.form:
        abort(400)
    try:
        product_limit = request.form.get("product_limit", "").strip()
        category_limit = request.form.get("category_limit", "").strip()
        if product_limit and not 1 <= int(product_limit) <= 2_147_483_647:
            raise ValueError
        if category_limit and not 1 <= int(category_limit) <= 2_147_483_647:
            raise ValueError
    except (ValueError, TypeError):
        flash("Limite inválido.", "error")
        return redirect(url_for("admin.dashboard"))

    new_product_limit = int(product_limit) if product_limit else None
    new_category_limit = int(category_limit) if category_limit else None
    for restaurant in Restaurant.query.filter_by(plan_id=plan.id).all():
        if new_product_limit is not None and len(restaurant.products) > new_product_limit:
            flash(f"{restaurant.name} excede o novo limite de produtos. Realoque produtos antes de reduzir o limite.", "error")
            return redirect(url_for("admin.dashboard"))
        if new_category_limit is not None and len(restaurant.categories) > new_category_limit:
            flash(f"{restaurant.name} excede o novo limite de categorias. Realoque categorias antes de reduzir o limite.", "error")
            return redirect(url_for("admin.dashboard"))
    plan.product_limit = new_product_limit
    plan.category_limit = new_category_limit
    audit("plan.updated", "plan", plan.id, {
        "product_limit": new_product_limit,
        "category_limit": new_category_limit,
    })
    db.session.commit()
    flash("Plano atualizado.", "success")
    return redirect(url_for("admin.dashboard"))


def _valid_email(email):
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email))


@bp.get("/auditoria")
@require_superadmin
def audit_log():
    records = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(200).all()
    return render_template("audit.html", records=records)


@bp.get("/pagamentos")
@require_superadmin
def payment_history():
    payments = Payment.query.order_by(Payment.created_at.desc()).limit(200).all()
    subscriptions = Subscription.query.order_by(Subscription.created_at.desc()).limit(200).all()
    return render_template("finance.html", payments=payments, subscriptions=subscriptions)
