from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_user, logout_user

from .models import User

bp = Blueprint("auth", __name__)


@bp.route("/entrar", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("admin.dashboard" if current_user.is_superadmin else "restaurant.dashboard"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = User.query.filter_by(email=email, is_active=True).first()
        if user and user.check_password(password):
            login_user(user, remember=False, fresh=True)
            return redirect(url_for(
                "admin.dashboard" if user.is_superadmin else "restaurant.dashboard"
            ))
        flash("E-mail ou senha inválidos.", "error")
    return render_template("login.html")


@bp.post("/sair")
def logout():
    logout_user()
    return redirect(url_for("auth.login"))
