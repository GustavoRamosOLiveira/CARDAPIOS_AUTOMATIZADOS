import json
import re
import io
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from .extensions import db
from .models import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    AuditLog,
    LandingPageConfig,
    Category,
    Payment,
    Plan,
    Product,
    ProductReview,
    Restaurant,
    Subscription,
    User,
    utcnow,
)
from .permissions import can_access_menu, is_trial_active, require_superadmin
from .seed import slugify
from .landing_page import DEFAULT_LANDING_PAGE, validate_landing_page
from sqlalchemy.orm import joinedload

bp = Blueprint("admin", __name__)
ADMIN_TIMEZONE = ZoneInfo("America/Sao_Paulo")


def _landing_config_record():
    record = db.session.get(LandingPageConfig, 1)
    if record is None:
        record = LandingPageConfig(
            id=1,
            draft_json=json.dumps(DEFAULT_LANDING_PAGE, ensure_ascii=False),
            published_json=None,
        )
        db.session.add(record)
        db.session.flush()
    return record


@bp.get("/landing")
@require_superadmin
def landing_editor():
    record = db.session.get(LandingPageConfig, 1)
    draft = DEFAULT_LANDING_PAGE
    published = None
    if record:
        try:
            draft = validate_landing_page(json.loads(record.draft_json))
            published = validate_landing_page(json.loads(record.published_json)) if record.published_json else None
        except (ValueError, TypeError, json.JSONDecodeError):
            current_app.logger.error("landing_page_config_invalid")
            draft = DEFAULT_LANDING_PAGE
    return render_template("landing_editor.html", landing=draft, published=published)


@bp.post("/landing/salvar")
@require_superadmin
def save_landing_draft():
    payload = request.get_json(silent=True)
    try:
        config = validate_landing_page(payload)
    except (ValueError, TypeError) as error:
        return jsonify(error=str(error)), 400
    record = _landing_config_record()
    record.draft_json = json.dumps(config, ensure_ascii=False)
    record.updated_at = utcnow()
    db.session.commit()
    return jsonify(ok=True, message="Rascunho salvo.")


@bp.post("/landing/publicar")
@require_superadmin
def publish_landing_draft():
    payload = request.get_json(silent=True)
    try:
        config = validate_landing_page(payload)
    except (ValueError, TypeError) as error:
        return jsonify(error=str(error)), 400
    record = _landing_config_record()
    serialized = json.dumps(config, ensure_ascii=False)
    record.draft_json = serialized
    record.published_json = serialized
    record.updated_at = utcnow()
    db.session.commit()
    return jsonify(ok=True, message="Página publicada.")


@bp.post("/landing/cancelar")
@require_superadmin
def cancel_landing_draft():
    record = _landing_config_record()
    record.draft_json = record.published_json or json.dumps(DEFAULT_LANDING_PAGE, ensure_ascii=False)
    record.updated_at = utcnow()
    db.session.commit()
    return jsonify(ok=True, config=json.loads(record.draft_json), message="Alterações descartadas.")


@bp.post("/landing/restaurar")
@require_superadmin
def reset_landing_draft():
    record = _landing_config_record()
    record.draft_json = json.dumps(DEFAULT_LANDING_PAGE, ensure_ascii=False)
    record.updated_at = utcnow()
    db.session.commit()
    return jsonify(ok=True, config=DEFAULT_LANDING_PAGE, message="Conteúdo padrão restaurado no rascunho.")



@bp.post("/landing/imagem")
@require_superadmin
def upload_landing_image():
    import os
    import uuid

    upload = request.files.get("image")

    if not upload or not upload.filename:
        return jsonify(error="Selecione uma imagem."), 400

    raw = upload.stream.read(1_500_001)

    if not raw or len(raw) > 1_500_000:
        return jsonify(
            error="A imagem deve ter no máximo 1,5 MB."
        ), 400

    try:
        from PIL import Image, ImageOps, UnidentifiedImageError

        Image.MAX_IMAGE_PIXELS = 20_000_000

        with Image.open(io.BytesIO(raw)) as source:
            if source.format not in {"JPEG", "PNG", "WEBP"}:
                return jsonify(
                    error="Envie uma imagem JPEG, PNG ou WebP."
                ), 400

            if source.width * source.height > 20_000_000:
                return jsonify(
                    error="A resolução da imagem é muito grande."
                ), 400


            source.verify()

        with Image.open(io.BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((1800, 1800), Image.Resampling.LANCZOS)

            output = io.BytesIO()
            image.save(
                output,
                format="JPEG",
                quality=84,
                optimize=True,
            )
            output.seek(0)

    except (
        OSError,
        ValueError,
        Image.DecompressionBombError,
        UnidentifiedImageError,
    ):
        return jsonify(
            error="Não foi possível validar essa imagem."
        ), 400

    try:
        import cloudinary
        import cloudinary.uploader

        cloud_name = os.environ.get("CLOUDINARY_CLOUD_NAME")
        api_key = os.environ.get("CLOUDINARY_API_KEY")
        api_secret = os.environ.get("CLOUDINARY_API_SECRET")

        if not all((cloud_name, api_key, api_secret)):
            current_app.logger.error(
                "Credenciais do Cloudinary não configuradas."
            )
            return jsonify(
                error="O serviço de imagens não está configurado."
            ), 500

        cloudinary.config(
            cloud_name=cloud_name,
            api_key=api_key,
            api_secret=api_secret,
            secure=True,
        )

        result = cloudinary.uploader.upload(
            output,
            folder="cardapios/landing",
            public_id=uuid.uuid4().hex,
            resource_type="image",
            overwrite=False,
        )

        image_url = result.get("secure_url")

        if not image_url:
            raise RuntimeError("Cloudinary não retornou uma URL segura.")

        return jsonify(image_url=image_url)

    except Exception:
        current_app.logger.exception(
            "Falha no upload da imagem da landing page."
        )

        return jsonify(
            error="Não foi possível enviar a imagem ao Cloudinary."
        ), 500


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


def audit(action, target_type, target_id, details=None, *, restaurant_id=None):
    from flask_login import current_user

    if restaurant_id is None:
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
    return redirect(url_for("admin.finance_dashboard"))


@bp.get("/avaliacoes")
@require_superadmin
def reviews_overview():
    status = request.args.get("status", "all")
    rating = request.args.get("rating", "all")
    restaurant_id = request.args.get("restaurant", "all")
    if status not in {"all", "pending", "published", "hidden"}:
        status = "all"
    if rating not in {"all", "1", "2", "3", "4", "5"}:
        rating = "all"
    query = ProductReview.query.options(
        joinedload(ProductReview.restaurant), joinedload(ProductReview.product),
    ).order_by(ProductReview.created_at.desc(), ProductReview.id.desc())
    if status != "all":
        query = query.filter(ProductReview.status == status)
    if rating != "all":
        query = query.filter(ProductReview.rating == int(rating))
    if restaurant_id.isdigit():
        query = query.filter(ProductReview.restaurant_id == int(restaurant_id))
    else:
        restaurant_id = "all"
    records = query.limit(500).all()
    return render_template(
        "admin_reviews.html", reviews=records,
        restaurants=Restaurant.query.order_by(Restaurant.name).all(),
        status_filter=status, rating_filter=rating,
        restaurant_filter=restaurant_id,
    )


def _finance_local_month_start(today):
    return datetime.combine(today.replace(day=1), time.min, ADMIN_TIMEZONE)


@bp.get("/financeiro")
@require_superadmin
def finance_dashboard():
    today = _today_local()
    month_start = _finance_local_month_start(today).astimezone(timezone.utc)
    next_month_date = date(today.year + (today.month == 12), 1 if today.month == 12 else today.month + 1, 1)
    next_month_start = datetime.combine(next_month_date, time.min, ADMIN_TIMEZONE).astimezone(timezone.utc)
    received_all_cents = db.session.query(db.func.coalesce(db.func.sum(Payment.amount_cents), 0)).filter(
        Payment.status == "approved", Payment.currency == "BRL", Payment.approved_at.is_not(None),
    ).scalar()
    received_month_cents = db.session.query(db.func.coalesce(db.func.sum(Payment.amount_cents), 0)).filter(
        Payment.status == "approved", Payment.currency == "BRL",
        Payment.approved_at >= month_start, Payment.approved_at < next_month_start,
    ).scalar()
    restaurants = Restaurant.query.order_by(Restaurant.name).all()
    plans = Plan.query.order_by(Plan.name).all()
    latest_subscriptions = {}
    for subscription in Subscription.query.order_by(Subscription.created_at.desc(), Subscription.id.desc()).all():
        latest_subscriptions.setdefault((subscription.restaurant_id, subscription.plan_id), subscription)
    payment_statuses = dict(db.session.query(Payment.status, db.func.count(Payment.id)).group_by(Payment.status).all())

    status_filter = request.args.get("status", "all")
    plan_filter = request.args.get("plan", "all")
    search = request.args.get("q", "").strip()[:120]
    if status_filter not in {"all", "active", "pending", "overdue", "blocked"}:
        status_filter = "all"
    if plan_filter != "all" and not any(str(plan.id) == plan_filter for plan in plans):
        plan_filter = "all"
    state_totals = {"active": 0, "pending": 0, "overdue": 0, "blocked": 0}
    subscription_rows = []
    for restaurant in restaurants:
        subscription = latest_subscriptions.get((restaurant.id, restaurant.plan_id))
        due_label, _warning = _subscription_status(restaurant.subscription_due_date, today)
        if restaurant.access_override == "blocked" or not restaurant.is_active:
            state = "blocked"
            state_label = "Bloqueada" if restaurant.access_override == "blocked" else "Desativada"
        elif restaurant.subscription_due_date and restaurant.subscription_due_date < today:
            state, state_label = "overdue", due_label
        elif subscription and subscription.status == "authorized" and can_access_menu(restaurant):
            state, state_label = "active", "Ativa"
        else:
            state, state_label = "pending", "Pendente / sem confirma\u00e7\u00e3o"
        state_totals[state] += 1
        last_payment = Payment.query.filter_by(restaurant_id=restaurant.id).filter(
            Payment.status == "approved", Payment.currency == "BRL", Payment.approved_at.is_not(None),
        ).order_by(Payment.approved_at.desc(), Payment.id.desc()).first()
        row = {
            "restaurant": restaurant,
            "subscription": subscription,
            "state": state,
            "state_label": state_label,
            "due_label": due_label,
            "monthly_amount_cents": subscription.amount_cents if subscription else None,
            "last_payment": last_payment,
        }
        if status_filter != "all" and state != status_filter:
            continue
        if plan_filter != "all" and str(restaurant.plan_id) != plan_filter:
            continue
        if search and search.casefold() not in restaurant.name.casefold() and search.casefold() not in restaurant.slug.casefold():
            continue
        subscription_rows.append(row)

    selected_restaurant_id = request.args.get("payment_restaurant", "all")
    selected_payment_status = request.args.get("payment_status", "all")
    payments_query = Payment.query.join(Restaurant).order_by(Payment.created_at.desc(), Payment.id.desc())
    if selected_restaurant_id.isdigit():
        payments_query = payments_query.filter(Payment.restaurant_id == int(selected_restaurant_id))
    else:
        selected_restaurant_id = "all"
    if selected_payment_status in {"approved", "pending", "rejected", "cancelled", "refunded", "charged_back"}:
        payments_query = payments_query.filter(Payment.status == selected_payment_status)
    else:
        selected_payment_status = "all"
    payments = payments_query.limit(200).all()

    upcoming_end = today + timedelta(days=30)
    upcoming_due = [restaurant for restaurant in restaurants if restaurant.subscription_due_date and today <= restaurant.subscription_due_date <= upcoming_end]
    month_history = []
    for offset in range(5, -1, -1):
        month_number = today.month - offset
        year = today.year
        while month_number <= 0:
            month_number += 12
            year -= 1
        start_date = date(year, month_number, 1)
        end_date = date(year + (month_number == 12), 1 if month_number == 12 else month_number + 1, 1)
        start_at = datetime.combine(start_date, time.min, ADMIN_TIMEZONE).astimezone(timezone.utc)
        end_at = datetime.combine(end_date, time.min, ADMIN_TIMEZONE).astimezone(timezone.utc)
        amount = db.session.query(db.func.coalesce(db.func.sum(Payment.amount_cents), 0)).filter(
            Payment.status == "approved", Payment.currency == "BRL",
            Payment.approved_at >= start_at, Payment.approved_at < end_at,
        ).scalar()
        month_history.append({"label": start_date.strftime("%m/%Y"), "amount_cents": amount})

    return render_template(
        "finance.html", restaurants=restaurants, plans=plans,
        subscription_rows=subscription_rows, payments=payments,
        today=today, upcoming_due=upcoming_due, month_history=month_history,
        metrics={
            "restaurants": len(restaurants),
            "active_subscriptions": state_totals["active"],
            "overdue": state_totals["overdue"],
            "pending_payments": payment_statuses.get("pending", 0),
            "received_payments": payment_statuses.get("approved", 0),
            "received_month_cents": received_month_cents or 0,
            "received_all_cents": received_all_cents or 0,
        },
        search=search, status_filter=status_filter, plan_filter=plan_filter,
        selected_restaurant_id=selected_restaurant_id,
        selected_payment_status=selected_payment_status,
    )


@bp.post("/financeiro/pagamentos")
@require_superadmin
def record_manual_payment():
    restaurant_raw = request.form.get("restaurant_id", "")
    amount_raw = request.form.get("amount", "").strip().replace(",", ".")
    paid_on_raw = request.form.get("paid_on", "").strip()
    if not restaurant_raw.isdigit():
        abort(400, description="Selecione um restaurante v\u00e1lido.")
    restaurant = db.session.get(Restaurant, int(restaurant_raw))
    if not restaurant:
        abort(404)
    try:
        amount = Decimal(amount_raw)
        paid_on = date.fromisoformat(paid_on_raw)
    except (InvalidOperation, ValueError):
        abort(400, description="Informe valor e data v\u00e1lidos.")
    if paid_on > _today_local():
        abort(400, description="A data do pagamento n\u00e3o pode estar no futuro.")
    if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2:
        abort(400, description="O valor deve ser positivo e ter no m\u00e1ximo duas casas decimais.")
    amount_cents = int(amount * 100)
    if amount_cents > 2_147_483_647:
        abort(400, description="O valor informado excede o limite aceito.")
    paid_at = datetime.combine(paid_on, time.min, ADMIN_TIMEZONE).astimezone(timezone.utc)
    payment = Payment(
        provider_id=None, restaurant_id=restaurant.id, subscription_id=None,
        amount_cents=amount_cents, currency="BRL", status="approved", approved_at=paid_at,
        created_at=utcnow(),
    )
    db.session.add(payment)
    db.session.flush()
    audit("financial.payment.recorded", "payment", payment.id, {
        "amount_cents": amount_cents, "paid_on": paid_on.isoformat(), "source": "manual",
    }, restaurant_id=restaurant.id)
    db.session.commit()
    flash("Pagamento manual registrado no hist\u00f3rico financeiro.", "success")
    return redirect(url_for("admin.finance_dashboard"))
