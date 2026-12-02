import json
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from .extensions import db
from .models import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    AuditLog,
    Category,
    Payment,
    Plan,
    Product,
    Restaurant,
    Subscription,
    User,
    utcnow,
)
from .permissions import can_access_menu, is_trial_active, require_superadmin
from .seed import slugify

bp = Blueprint("admin", __name__)
ADMIN_TIMEZONE = ZoneInfo("America/Sao_Paulo")


def _today_local():
    return datetime.now(ADMIN_TIMEZONE).date()


def _subscription_status(due_date, today):
    if due_date is None:
        return "Sem vencimento definido", None
    days_left = (due_date - today).days
    if days_left < 0:
        return f"Vencida há {abs(days_left)} dia(s)", "overdue"
    if days_left == 0:
        return "Vence hoje", "today"
    if days_left <= 3:
        return f"Vence em {days_left} dia(s)", "three_days"
    if days_left <= 7:
        return f"Vence em {days_left} dia(s)", "seven_days"
    return "Em dia", None


def _subscription_dashboard_data(restaurants):
    today = _today_local()
    due_status = {}
    access_status = {}
    warning_groups = {
        "overdue": {"label": "Vencidos", "restaurants": []},
        "today": {"label": "Vencem hoje", "restaurants": []},
        "three_days": {"label": "Vencem em até 3 dias", "restaurants": []},
        "seven_days": {"label": "Vencem em até 7 dias", "restaurants": []},
    }
    for restaurant in restaurants:
        status, warning_key = _subscription_status(restaurant.subscription_due_date, today)
        due_status[restaurant.id] = status
        if warning_key:
            warning_groups[warning_key]["restaurants"].append(restaurant)
        if restaurant.access_override == "blocked":
            access_status[restaurant.id] = {"label": "Bloqueado", "kind": "blocked"}
        elif not restaurant.is_active:
            access_status[restaurant.id] = {"label": "Desativado", "kind": "blocked"}
        elif can_access_menu(restaurant):
            access_status[restaurant.id] = {"label": "Ativo", "kind": "active"}
        else:
            access_status[restaurant.id] = {
                "label": "Sem acesso confirmado",
                "kind": "pending",
            }

    history_records = AuditLog.query.filter(
        AuditLog.action.in_((
            "restaurant.subscription_due_date.updated",
            "restaurant.access.blocked",
            "restaurant.access.unblocked",
        )),
    ).order_by(AuditLog.created_at.desc()).limit(50).all()
    restaurant_names = {str(item.id): item.name for item in restaurants}
    history = []
    for record in history_records:
        details = json.loads(record.details_json or "{}")
        if record.action == "restaurant.subscription_due_date.updated":
            action_label = "Vencimento atualizado"
            previous = details.get("previous_due_date") or "sem data"
            current = details.get("due_date") or "sem data"
            description = f"{previous} → {current}"
        elif record.action == "restaurant.access.blocked":
            action_label = "Restaurante bloqueado"
            description = details.get("reason") or "Sem motivo informado"
        else:
            action_label = "Restaurante desbloqueado"
            description = "Acesso restaurado"
        history.append({
            "record": record,
            "restaurant_name": restaurant_names.get(
                record.target_id,
                f"Restaurante #{record.target_id}",
            ),
            "action_label": action_label,
            "description": description,
            "created_at": (
                record.created_at.replace(tzinfo=timezone.utc)
                if record.created_at.tzinfo is None else record.created_at
            ).astimezone(ADMIN_TIMEZONE).strftime("%d/%m/%Y %H:%M"),
        })
    return (
        due_status,
        access_status,
        [
            group for group in warning_groups.values()
            if group["restaurants"]
        ],
        history,
    )


def audit(action, target_type, target_id, details=None):
    from flask_login import current_user

    restaurant_id = (
        int(target_id)
        if target_type == "restaurant" and str(target_id).isdigit()
        else current_user.restaurant_id
    )
    db.session.add(AuditLog(
        actor_id=current_user.id,
        restaurant_id=restaurant_id,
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
    due_status, access_status, due_warnings, subscription_history = (
        _subscription_dashboard_data(restaurants)
    )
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
                           trial_access={restaurant.id: is_trial_active(restaurant) for restaurant in restaurants},
                           due_status=due_status, access_status=access_status,
                           due_warnings=due_warnings, subscription_history=subscription_history)


@bp.post("/restaurantes")
@require_superadmin
def create_restaurant():
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    phone = re.sub(r"\D", "", request.form.get("phone", ""))[:30]
    plan = Plan.query.filter_by(slug=request.form.get("plan"), is_active=True).first()
    slug = slugify(request.form.get("slug", "") or name)[:80]
    if not name or len(name) > 120 or not slug or not plan or not _valid_email(email) or not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH or (phone and len(phone) < 10):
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
    if not plan or override not in ("", "free"):
        abort(400)
    name = request.form.get("name", "").strip()
    slug = slugify(request.form.get("slug", "") or name)[:80]
    phone = re.sub(r"\D", "", request.form.get("phone", ""))[:30]
    if not name or len(name) > 120 or not slug or (phone and len(phone) < 10):
        abort(400)
    collision = Restaurant.query.filter(Restaurant.slug == slug, Restaurant.id != restaurant.id).first()
    if collision:
        flash("Esse link já está em uso.", "error")
        return redirect(url_for("admin.dashboard"))
    if plan.product_limit is not None and Product.query.filter_by(
        restaurant_id=restaurant.id, is_active=True,
    ).count() > plan.product_limit:
        flash("O restaurante excede o limite de produtos do plano escolhido.", "error")
        return redirect(url_for("admin.dashboard"))
    if plan.category_limit is not None and Category.query.filter_by(
        restaurant_id=restaurant.id, is_active=True,
    ).count() > plan.category_limit:
        flash("O restaurante excede o limite de categorias do plano escolhido.", "error")
        return redirect(url_for("admin.dashboard"))
    restaurant.name = name
    restaurant.slug = slug
    restaurant.phone = phone
    restaurant.plan_id = plan.id
    if restaurant.access_override != "blocked":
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


@bp.post("/restaurantes/<int:restaurant_id>/vencimento")
@require_superadmin
def update_subscription_due_date(restaurant_id):
    restaurant = db.get_or_404(Restaurant, restaurant_id)
    raw_due_date = request.form.get("subscription_due_date", "").strip()
    try:
        due_date = date.fromisoformat(raw_due_date) if raw_due_date else None
    except ValueError:
        abort(400, description="Informe uma data de vencimento válida.")
    if due_date != restaurant.subscription_due_date:
        previous_date = (
            restaurant.subscription_due_date.isoformat()
            if restaurant.subscription_due_date else None
        )
        restaurant.subscription_due_date = due_date
        audit("restaurant.subscription_due_date.updated", "restaurant", restaurant.id, {
            "previous_due_date": previous_date,
            "due_date": due_date.isoformat() if due_date else None,
        })
        db.session.commit()
        flash("Data de vencimento atualizada.", "success")
    else:
        flash("A data de vencimento não foi alterada.", "info")
    return redirect(url_for("admin.dashboard"))


@bp.post("/restaurantes/<int:restaurant_id>/bloquear")
@require_superadmin
def block_restaurant(restaurant_id):
    restaurant = db.get_or_404(Restaurant, restaurant_id)
    reason = request.form.get("reason", "").strip()
    if len(reason) > 500:
        abort(400, description="O motivo pode ter no máximo 500 caracteres.")
    if not restaurant.is_active:
        flash("O restaurante está desativado; seu acesso já está indisponível.", "info")
        return redirect(url_for("admin.dashboard"))
    if restaurant.access_override == "blocked":
        flash("O restaurante já está bloqueado.", "info")
        return redirect(url_for("admin.dashboard"))

    previous_override = restaurant.access_override
    previous_courtesy = restaurant.courtesy
    restaurant.access_override = "blocked"
    details = {
        "previous_access_override": previous_override,
        "previous_courtesy": previous_courtesy,
    }
    if reason:
        details["reason"] = reason
    audit("restaurant.access.blocked", "restaurant", restaurant.id, details)
    db.session.commit()
    flash("Restaurante bloqueado. Nenhum dado foi removido.", "success")
    return redirect(url_for("admin.dashboard"))


@bp.post("/restaurantes/<int:restaurant_id>/desbloquear")
@require_superadmin
def unblock_restaurant(restaurant_id):
    restaurant = db.get_or_404(Restaurant, restaurant_id)
    if restaurant.access_override != "blocked":
        flash("O restaurante não está bloqueado manualmente.", "info")
        return redirect(url_for("admin.dashboard"))

    latest_block = AuditLog.query.filter_by(
        action="restaurant.access.blocked",
        target_type="restaurant",
        target_id=str(restaurant.id),
    ).order_by(AuditLog.created_at.desc()).first()
    previous_override = "free" if restaurant.courtesy else None
    previous_courtesy = restaurant.courtesy
    if latest_block:
        details = json.loads(latest_block.details_json or "{}")
        restored_override = details.get("previous_access_override")
        if restored_override in (None, "free"):
            previous_override = restored_override
        previous_courtesy = bool(
            details.get("previous_courtesy", previous_courtesy)
        )
    restaurant.access_override = previous_override
    restaurant.courtesy = previous_courtesy
    audit("restaurant.access.unblocked", "restaurant", restaurant.id, {
        "restored_access_override": previous_override,
    })
    db.session.commit()
    flash("Restaurante desbloqueado. O acesso anterior foi restaurado.", "success")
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
        if new_product_limit is not None and Product.query.filter_by(
            restaurant_id=restaurant.id, is_active=True,
        ).count() > new_product_limit:
            flash(f"{restaurant.name} excede o novo limite de produtos. Realoque produtos antes de reduzir o limite.", "error")
            return redirect(url_for("admin.dashboard"))
        if new_category_limit is not None and Category.query.filter_by(
            restaurant_id=restaurant.id, is_active=True,
        ).count() > new_category_limit:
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
    return len(email) <= 255 and bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email))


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
