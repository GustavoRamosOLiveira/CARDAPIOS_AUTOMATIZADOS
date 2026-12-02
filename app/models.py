import json
from datetime import datetime, timezone

from flask_login import UserMixin
from sqlalchemy import ForeignKeyConstraint, Index, text
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db, login_manager
from .plan_prices import PLAN_PRICES_CENTS

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256


def utcnow():
    return datetime.now(timezone.utc)


MAX_PRODUCT_NAME_LENGTH = 255


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="restaurant")
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id"), nullable=True, index=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    restaurant = db.relationship("Restaurant", back_populates="users")

    @property
    def is_superadmin(self):
        return self.role == "superadmin"

    def set_password(self, password):
        if len(password) < MIN_PASSWORD_LENGTH or len(password) > MAX_PASSWORD_LENGTH:
            raise ValueError(
                f"A senha deve ter entre {MIN_PASSWORD_LENGTH} e {MAX_PASSWORD_LENGTH} caracteres."
            )
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def __init__(self, **kwargs):
        password = kwargs.pop("password", None)
        super().__init__(**kwargs)
        if password:
            self.set_password(password)


class Plan(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    slug = db.Column(db.String(30), unique=True, nullable=False)
    name = db.Column(db.String(40), nullable=False)
    price_cents = db.Column(db.Integer, nullable=False)
    product_limit = db.Column(db.Integer, nullable=True)
    category_limit = db.Column(db.Integer, nullable=True)
    features_json = db.Column(db.Text, nullable=False, default="{}")
    is_active = db.Column(db.Boolean, nullable=False, default=True)

    @property
    def official_price_cents(self):
        return PLAN_PRICES_CENTS.get(self.slug)

    @property
    def features(self):
        return json.loads(self.features_json or "{}")


class Restaurant(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    slug = db.Column(db.String(80), unique=True, nullable=False, index=True)
    phone = db.Column(db.String(30), nullable=False, default="")
    contact_email = db.Column(db.String(255), nullable=False, default="")
    description = db.Column(db.String(500), nullable=False, default="")
    address = db.Column(db.String(250), nullable=False, default="")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    access_override = db.Column(db.String(20), nullable=True)  # NULL=automatic, free, blocked
    courtesy = db.Column(db.Boolean, nullable=False, default=False)
    plan_id = db.Column(db.Integer, db.ForeignKey("plan.id"), nullable=False)
    theme_json = db.Column(db.Text, nullable=False, default="{}")
    opening_hours = db.Column(db.String(500), nullable=False, default="")
    delivery_fee_cents = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    trial_started_at = db.Column(db.DateTime(timezone=True), nullable=True)
    trial_ends_at = db.Column(db.DateTime(timezone=True), nullable=True)
    subscription_due_date = db.Column(db.Date, nullable=True)

    plan = db.relationship("Plan")
    users = db.relationship("User", back_populates="restaurant", cascade="all, delete-orphan")
    categories = db.relationship("Category", back_populates="restaurant", cascade="all, delete-orphan")
    products = db.relationship("Product", back_populates="restaurant", cascade="all, delete-orphan")
    subscriptions = db.relationship("Subscription", back_populates="restaurant", cascade="all, delete-orphan")
    payments = db.relationship("Payment", back_populates="restaurant", cascade="all, delete-orphan")
    orders = db.relationship("Order", back_populates="restaurant", cascade="all, delete-orphan")
    coupons = db.relationship("Coupon", back_populates="restaurant", cascade="all, delete-orphan")
    delivery_rates = db.relationship("DeliveryRate", back_populates="restaurant", cascade="all, delete-orphan")
    audit_logs = db.relationship("AuditLog", back_populates="restaurant")


class Category(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    restaurant = db.relationship("Restaurant", back_populates="categories")
    products = db.relationship(
        "Product", back_populates="category", foreign_keys="Product.category_id",
    )
    __table_args__ = (
        db.UniqueConstraint("restaurant_id", "name"),
        db.UniqueConstraint("id", "restaurant_id", name="uq_category_id_restaurant"),
    )


class Product(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id"), nullable=False, index=True)
    category_id = db.Column(db.Integer, db.ForeignKey("category.id"), nullable=False, index=True)
    name = db.Column(db.String(MAX_PRODUCT_NAME_LENGTH), nullable=False)
    description = db.Column(db.String(500), nullable=False, default="")
    price_cents = db.Column(db.Integer, nullable=False)
    image_url = db.Column(db.String(500), nullable=False, default="")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    is_featured = db.Column(db.Boolean, nullable=False, default=False)
    available_from = db.Column(db.DateTime(timezone=True), nullable=True)
    available_until = db.Column(db.DateTime(timezone=True), nullable=True)
    restaurant = db.relationship("Restaurant", back_populates="products")
    category = db.relationship(
        "Category", back_populates="products", foreign_keys=[category_id],
    )
    addons = db.relationship("ProductAddon", back_populates="product", cascade="all, delete-orphan")
    __table_args__ = (
        ForeignKeyConstraint(
            ["category_id", "restaurant_id"],
            ["category.id", "category.restaurant_id"],
            name="fk_product_category_tenant",
        ),
    )


class ProductAddon(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    price_cents = db.Column(db.Integer, nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    product = db.relationship("Product", back_populates="addons")


class Subscription(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id"), nullable=False, index=True)
    plan_id = db.Column(db.Integer, db.ForeignKey("plan.id"), nullable=False)
    amount_cents = db.Column(db.Integer, nullable=False, default=0)
    provider_id = db.Column(db.String(100), unique=True, nullable=True, index=True)
    status = db.Column(db.String(30), nullable=False, default="pending")
    checkout_url = db.Column(db.String(1000), nullable=True)
    external_reference = db.Column(db.String(120), nullable=False, unique=True)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    restaurant = db.relationship("Restaurant", back_populates="subscriptions")
    plan = db.relationship("Plan")
    __table_args__ = (
        db.UniqueConstraint("id", "restaurant_id", name="uq_subscription_id_restaurant"),
        Index(
            "uq_subscription_open_per_restaurant",
            "restaurant_id",
            unique=True,
            sqlite_where=text("status IN ('pending', 'authorized', 'paused')"),
            postgresql_where=text("status IN ('pending', 'authorized', 'paused')"),
        ),
    )


class Payment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    provider_id = db.Column(db.String(100), unique=True, nullable=False, index=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id"), nullable=False, index=True)
    subscription_id = db.Column(db.Integer, db.ForeignKey("subscription.id"), nullable=True)
    amount_cents = db.Column(db.Integer, nullable=False)
    currency = db.Column(db.String(8), nullable=False, default="BRL")
    status = db.Column(db.String(30), nullable=False)
    approved_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    restaurant = db.relationship("Restaurant", back_populates="payments")
    subscription = db.relationship("Subscription", foreign_keys=[subscription_id])
    __table_args__ = (
        ForeignKeyConstraint(
            ["subscription_id", "restaurant_id"],
            ["subscription.id", "subscription.restaurant_id"],
            name="fk_payment_subscription_tenant",
        ),
    )


class Coupon(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id"), nullable=False, index=True)
    code = db.Column(db.String(40), nullable=False)
    discount_percent = db.Column(db.Integer, nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=True)
    restaurant = db.relationship("Restaurant", back_populates="coupons")
    __table_args__ = (db.UniqueConstraint("restaurant_id", "code"),)


class WebhookEvent(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    event_key = db.Column(db.String(180), unique=True, nullable=False)
    event_type = db.Column(db.String(80), nullable=False)
    processed_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class LoginRateLimit(db.Model):
    ip_hash = db.Column(db.String(64), primary_key=True)
    attempts = db.Column(db.Integer, nullable=False)
    window_started_at = db.Column(db.DateTime(timezone=True), nullable=False, index=True)


class AuditLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id"), nullable=True, index=True)
    action = db.Column(db.String(100), nullable=False)
    target_type = db.Column(db.String(50), nullable=False)
    target_id = db.Column(db.String(100), nullable=False)
    details_json = db.Column(db.Text, nullable=False, default="{}")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    actor = db.relationship("User")
    restaurant = db.relationship("Restaurant", back_populates="audit_logs")


class DeliveryRate(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id"), nullable=False, index=True)
    city = db.Column(db.String(100), nullable=False)
    city_key = db.Column(db.String(100), nullable=False)
    state = db.Column(db.String(2), nullable=False)
    fee_cents = db.Column(db.Integer, nullable=False)
    restaurant = db.relationship("Restaurant", back_populates="delivery_rates")
    __table_args__ = (
        db.UniqueConstraint(
            "restaurant_id", "city_key", "state",
            name="uq_delivery_rate_restaurant_city_state",
        ),
    )


class Order(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id"), nullable=False, index=True)
    idempotency_key = db.Column(db.String(36), unique=True, nullable=True)
    customer_name = db.Column(db.String(120), nullable=False)
    customer_phone = db.Column(db.String(30), nullable=False)
    fulfillment = db.Column(db.String(20), nullable=False)
    address = db.Column(db.String(250), nullable=False, default="")
    delivery_city = db.Column(db.String(100), nullable=True)
    delivery_state = db.Column(db.String(2), nullable=True)
    payment_method = db.Column(db.String(30), nullable=False)
    notes = db.Column(db.String(500), nullable=False, default="")
    items_json = db.Column(db.Text, nullable=False)
    subtotal_cents = db.Column(db.Integer, nullable=False)
    delivery_fee_cents = db.Column(db.Integer, nullable=False, default=0)
    delivery_fee_status = db.Column(
        db.String(20), nullable=False, default="confirmed", server_default="confirmed",
    )
    total_cents = db.Column(db.Integer, nullable=False)
    discount_cents = db.Column(db.Integer, nullable=False, default=0)
    status = db.Column(db.String(30), nullable=False, default="Aguardando confirmação")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    restaurant = db.relationship("Restaurant", back_populates="orders")

    @property
    def items(self):
        return json.loads(self.items_json or "[]")


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))
