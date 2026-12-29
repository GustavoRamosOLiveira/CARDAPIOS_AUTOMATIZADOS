import json
import os
from pathlib import Path
from datetime import timezone
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import event
from dotenv import load_dotenv
from flask import Flask, g, render_template, request
from werkzeug.middleware.proxy_fix import ProxyFix

from .extensions import csrf, db, login_manager, migrate
from .menu_import import MAX_MENU_UPLOAD_BYTES

load_dotenv()


def _normalize_database_url(database_url):
    scheme, separator, remainder = database_url.partition("://")
    if separator and scheme.lower() in {"postgres", "postgresql"}:
        return f"postgresql+psycopg://{remainder}"
    return database_url


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    is_vercel = os.getenv("VERCEL", "") == "1"
    database_url = os.getenv("DATABASE_URL", "").strip()
    if database_url:
        database_uri = _normalize_database_url(database_url)
    else:
        database_uri = "sqlite:///" + str(Path(app.instance_path) / "cardapios.db")

    app.config.from_mapping(
        SECRET_KEY=os.getenv("SECRET_KEY", ""),
        SQLALCHEMY_DATABASE_URI=database_uri,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
        VERCEL=is_vercel,
        MENU_IMPORT_MAX_UPLOAD_BYTES=(
            min(MAX_MENU_UPLOAD_BYTES, 4 * 1024 * 1024)
            if is_vercel else MAX_MENU_UPLOAD_BYTES
        ),
        MENU_OCR_READER=None,
        APP_BASE_URL=os.getenv("APP_BASE_URL", "http://localhost:5000").rstrip("/"),
        CLOUDINARY_CLOUD_NAME=os.getenv("CLOUDINARY_CLOUD_NAME", ""),
        CLOUDINARY_API_KEY=os.getenv("CLOUDINARY_API_KEY", ""),
        CLOUDINARY_API_SECRET=os.getenv("CLOUDINARY_API_SECRET", ""),
        MERCADOPAGO_ENVIRONMENT=os.getenv("MERCADOPAGO_ENVIRONMENT", "").strip().lower(),
        MERCADOPAGO_SANDBOX_ACCESS_TOKEN=os.getenv("MERCADOPAGO_SANDBOX_ACCESS_TOKEN", ""),
        MERCADOPAGO_SANDBOX_WEBHOOK_SECRET=os.getenv("MERCADOPAGO_SANDBOX_WEBHOOK_SECRET", ""),
        MERCADOPAGO_PRODUCTION_ACCESS_TOKEN=os.getenv("MERCADOPAGO_PRODUCTION_ACCESS_TOKEN", ""),
        MERCADOPAGO_PRODUCTION_WEBHOOK_SECRET=os.getenv("MERCADOPAGO_PRODUCTION_WEBHOOK_SECRET", ""),
        WTF_CSRF_TIME_LIMIT=None,
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "false").lower() == "true",
    )
    if test_config:
        app.config.update(test_config)
    if test_config and "MENU_IMPORT_MAX_UPLOAD_BYTES" not in test_config:
        app.config["MENU_IMPORT_MAX_UPLOAD_BYTES"] = (
            min(MAX_MENU_UPLOAD_BYTES, 4 * 1024 * 1024)
            if app.config["VERCEL"] else MAX_MENU_UPLOAD_BYTES
        )
    if len(app.config["SECRET_KEY"]) < 32:
        raise RuntimeError("SECRET_KEY precisa conter pelo menos 32 caracteres aleatórios.")

    if app.config["VERCEL"]:
        database_uri = _normalize_database_url(app.config["SQLALCHEMY_DATABASE_URI"])
        if not database_uri.startswith("postgresql+psycopg://"):
            raise RuntimeError("Na Vercel, configure DATABASE_URL para PostgreSQL com psycopg 3.")
        app.config["SQLALCHEMY_DATABASE_URI"] = database_uri
        base_url = urlsplit(app.config["APP_BASE_URL"])
        if base_url.scheme != "https" or not base_url.hostname:
            raise RuntimeError("Na Vercel, APP_BASE_URL deve ser uma URL HTTPS válida.")
        app.config["SESSION_COOKIE_SECURE"] = True
        app.config["PREFERRED_URL_SCHEME"] = "https"
        engine_options = dict(app.config.get("SQLALCHEMY_ENGINE_OPTIONS", {}))
        engine_options.update(pool_size=1, max_overflow=0, pool_recycle=300)
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = engine_options
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    else:
        Path(app.instance_path).mkdir(parents=True, exist_ok=True)

    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    if app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite:"):
        with app.app_context():
            engine = db.engine

            @event.listens_for(engine, "connect")
            def enable_sqlite_foreign_keys(connection, _record):
                cursor = connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

    @app.before_request
    def set_menu_import_upload_limit():
        g.request_id = uuid4().hex
        g.request_started_at = perf_counter()
        if request.endpoint == "restaurant.preview_menu_import":
            request.max_content_length = app.config["MENU_IMPORT_MAX_UPLOAD_BYTES"]

    csrf.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Entre na sua conta para continuar."

    from . import models  # noqa: F401
    from .admin import bp as admin_bp
    from .auth import bp as auth_bp
    from .billing import bp as billing_bp
    from .menu import bp as menu_bp
    from .restaurant import bp as restaurant_bp
    from .offers_admin import bp as offers_admin_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp, url_prefix="/admin")
    app.register_blueprint(restaurant_bp, url_prefix="/painel")
    app.register_blueprint(offers_admin_bp, url_prefix="/painel")
    app.register_blueprint(menu_bp)
    app.register_blueprint(billing_bp, url_prefix="/cobranca")

    @app.context_processor
    def inject_template_state():
        from flask_login import current_user
        from .permissions import plan_features

        features = {}
        if current_user.is_authenticated and current_user.restaurant:
            features = plan_features(current_user.restaurant)
        return {
            "plan_features": features,
            "menu_import_max_mb": app.config["MENU_IMPORT_MAX_UPLOAD_BYTES"] // (1024 * 1024),
        }

    @app.template_filter("local_datetime")
    def local_datetime(value):
        if not value:
            return ""
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(ZoneInfo("America/Sao_Paulo")).strftime("%Y-%m-%dT%H:%M")

    @app.template_filter("brl")
    def format_brl(cents):
        value = int(cents)
        whole, fraction = divmod(abs(value), 100)
        whole_text = f"{whole:,}".replace(",", ".")
        return f"R$ {'-' if value < 0 else ''}{whole_text},{fraction:02d}"

    @app.after_request
    def add_security_headers(response):
        request_id = getattr(g, "request_id", None)
        if request_id:
            response.headers.setdefault("X-Request-ID", request_id)
        if request.path == "/health":
            response.headers.setdefault("Cache-Control", "no-store")
        elapsed = perf_counter() - getattr(g, "request_started_at", perf_counter())
        if response.status_code >= 500:
            app.logger.error(
                "request_failed request_id=%s method=%s endpoint=%s status=%s",
                request_id, request.method, request.endpoint, response.status_code,
            )
        elif elapsed >= 2:
            app.logger.warning(
                "slow_request request_id=%s method=%s endpoint=%s duration_ms=%d",
                request_id, request.method, request.endpoint, int(elapsed * 1000),
            )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response

    @app.errorhandler(404)
    def not_found(_error):
        return render_template("error.html", message="Página não encontrada."), 404

    @app.errorhandler(403)
    def forbidden(_error):
        return render_template("error.html", message="Você não tem permissão para acessar este recurso."), 403

    @app.cli.command("init-db")
    def init_db_command():
        """Apply schema migrations and seed the fixed plans and courtesy partner."""
        from flask_migrate import upgrade
        from .seed import seed_initial_data

        upgrade()
        seed_initial_data(app)
        print("Banco inicializado.")

    @app.cli.command("seed-data")
    def seed_data_command():
        """Seed the fixed plans and the initial courtesy partner after migrations."""
        from .seed import seed_initial_data

        seed_initial_data(app)
        print("Planos e parceiro inicial configurados.")

    @app.cli.command("sync-plan-prices")
    def sync_plan_prices_command():
        """Synchronize stored plan prices without changing existing subscriptions."""
        from .models import Plan
        from .plan_prices import PLAN_PRICES_CENTS

        plans = {plan.slug: plan for plan in Plan.query.all()}
        missing = set(PLAN_PRICES_CENTS) - plans.keys()
        if missing:
            raise RuntimeError(f"Planos oficiais ausentes no banco: {', '.join(sorted(missing))}.")
        changes = []
        for slug, price_cents in PLAN_PRICES_CENTS.items():
            plan = plans[slug]
            if plan.price_cents != price_cents:
                changes.append((slug, plan.price_cents, price_cents))
                plan.price_cents = price_cents
        if changes:
            db.session.commit()
            for slug, old_price, new_price in changes:
                print(f"{slug}: {old_price} -> {new_price} centavos")
        else:
            print("Os preços armazenados dos planos já correspondem aos valores oficiais.")
        print("Assinaturas e pagamentos existentes não foram alterados.")

    @app.cli.command("configure-demo-restaurant")
    def configure_initial_partner_command():
        """Ensure the demo restaurant has Premium access by administrative courtesy."""
        from .models import AuditLog, Plan, Restaurant
        from .seed import seed_initial_data

        seed_initial_data(app)
        restaurant = Restaurant.query.filter_by(slug="restaurante-demo").one()
        premium = Plan.query.filter_by(slug="premium").one()
        changes = {}
        if restaurant.plan_id != premium.id:
            restaurant.plan_id = premium.id
            changes["plan"] = "premium"
        if restaurant.access_override != "free":
            restaurant.access_override = "free"
            changes["access_override"] = "free"
        if not restaurant.courtesy:
            restaurant.courtesy = True
            changes["courtesy"] = True
        if not restaurant.is_active:
            restaurant.is_active = True
            changes["is_active"] = True
        if changes:
            db.session.add(AuditLog(
                action="restaurant.initial_courtesy_configured",
                target_type="restaurant",
                target_id=str(restaurant.id),
                details_json=json.dumps(changes),
            ))
            db.session.commit()
        print("Restaurante de demonstração configurado no Premium por cortesia administrativa.")

    @app.cli.command("create-admin")
    def create_admin_command():
        """Create the sole platform administrator using ADMIN_EMAIL and ADMIN_PASSWORD."""
        from .models import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, User

        email = os.getenv("ADMIN_EMAIL", "").strip().lower()
        password = os.getenv("ADMIN_PASSWORD", "")
        if not email or not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
            raise RuntimeError(
                f"Defina ADMIN_EMAIL e ADMIN_PASSWORD (entre {MIN_PASSWORD_LENGTH} e {MAX_PASSWORD_LENGTH} caracteres)."
            )
        if User.query.filter_by(role="superadmin").count():
            raise RuntimeError("Já existe um administrador principal; um segundo bootstrap foi recusado.")
        if User.query.filter_by(email=email).first():
            raise RuntimeError("Já existe uma conta com esse e-mail.")
        db.session.add(User(email=email, role="superadmin", password=password))
        db.session.commit()
        print("Administrador criado.")

    @app.cli.command("rotate-admin-password")
    def rotate_admin_password_command():
        """Update the sole administrator hash from ADMIN_EMAIL and ADMIN_PASSWORD."""
        from .models import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, User

        email = os.getenv("ADMIN_EMAIL", "").strip().lower()
        password = os.getenv("ADMIN_PASSWORD", "")
        if not email or not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
            raise RuntimeError(
                f"Defina ADMIN_EMAIL e ADMIN_PASSWORD (entre {MIN_PASSWORD_LENGTH} e {MAX_PASSWORD_LENGTH} caracteres)."
            )
        admins = User.query.filter_by(role="superadmin").all()
        if len(admins) != 1 or admins[0].email != email or not admins[0].is_active:
            raise RuntimeError("O e-mail deve corresponder à única conta administrativa ativa.")
        admins[0].set_password(password)
        db.session.commit()
        print("Senha do administrador atualizada.")

    return app
