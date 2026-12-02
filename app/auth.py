import hashlib
import hmac
from datetime import timedelta, timezone

from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_user, logout_user
from sqlalchemy import case
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .extensions import db
from .models import LoginRateLimit, User, utcnow

bp = Blueprint("auth", __name__)
LOGIN_LIMIT = 10
LOGIN_WINDOW = timedelta(minutes=15)


def _client_ip_hash():
    client_ip = request.remote_addr or "unknown"
    secret = current_app.config["SECRET_KEY"].encode("utf-8")
    return hmac.new(secret, client_ip.encode("utf-8"), hashlib.sha256).hexdigest()


def _login_rate_limited(ip_hash, now):
    bucket = db.session.get(LoginRateLimit, ip_hash)
    window_started_at = bucket.window_started_at if bucket else None
    if window_started_at and window_started_at.tzinfo is None:
        window_started_at = window_started_at.replace(tzinfo=timezone.utc)
    return bool(
        bucket
        and window_started_at > now - LOGIN_WINDOW
        and bucket.attempts >= LOGIN_LIMIT
    )


def _record_failed_login(ip_hash, now):
    cutoff = now - LOGIN_WINDOW
    dialect = db.session.get_bind().dialect.name
    insert = {
        "postgresql": postgres_insert,
        "sqlite": sqlite_insert,
    }.get(dialect)
    if insert is None:
        raise RuntimeError(f"Login rate limiting is not configured for database dialect {dialect}.")
    statement = insert(LoginRateLimit).values(
        ip_hash=ip_hash, attempts=1, window_started_at=now,
    )
    statement = statement.on_conflict_do_update(
        index_elements=[LoginRateLimit.ip_hash],
        set_={
            "attempts": case(
                (LoginRateLimit.window_started_at <= cutoff, 1),
                else_=LoginRateLimit.attempts + 1,
            ),
            "window_started_at": case(
                (LoginRateLimit.window_started_at <= cutoff, now),
                else_=LoginRateLimit.window_started_at,
            ),
        },
    )
    db.session.execute(statement)
    db.session.query(LoginRateLimit).filter(
        LoginRateLimit.window_started_at < now - timedelta(days=1),
    ).delete(synchronize_session=False)
    db.session.commit()
    return db.session.get(LoginRateLimit, ip_hash).attempts


@bp.route("/entrar", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("admin.dashboard" if current_user.is_superadmin else "restaurant.dashboard"))
    if request.method == "POST":
        now = utcnow()
        ip_hash = _client_ip_hash()
        if _login_rate_limited(ip_hash, now):
            flash("Muitas tentativas de acesso. Aguarde 15 minutos e tente novamente.", "error")
            return render_template("login.html"), 429
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = User.query.filter_by(email=email, is_active=True).first()
        if user and user.check_password(password):
            login_user(user, remember=False, fresh=True)
            return redirect(url_for(
                "admin.dashboard" if user.is_superadmin else "restaurant.dashboard"
            ))
        attempts = _record_failed_login(ip_hash, now)
        if attempts >= LOGIN_LIMIT:
            flash("Muitas tentativas de acesso. Aguarde 15 minutos e tente novamente.", "error")
            return render_template("login.html"), 429
        flash("E-mail ou senha inválidos.", "error")
    return render_template("login.html")


@bp.post("/sair")
def logout():
    logout_user()
    return redirect(url_for("auth.login"))
