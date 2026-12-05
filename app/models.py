import json
from datetime import datetime, timezone

from flask_login import UserMixin
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, func, text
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


class LandingPageConfig(db.Model):
    """Single-row site landing page draft and published snapshot."""
    id = db.Column(db.Integer, primary_key=True)
    draft_json = db.Column(db.Text, nullable=False)
    published_json = db.Column(db.Text, nullable=True)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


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
    audit_logs = db.relationship("AuditLog", back_populates="restaurant")
    delivery_cities = db.relationship(
        "DeliveryCity", back_populates="restaurant", cascade="all, delete-orphan",
    )


class DeliveryCity(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(
        db.Integer, db.ForeignKey("restaurant.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    name = db.Column(db.String(100), nullable=False)
    default_fee_cents = db.Column(db.Integer, nullable=False)
    restaurant = db.relationship("Restaurant", back_populates="delivery_cities")
    neighborhoods = db.relationship(
        "DeliveryNeighborhood", back_populates="city",
        cascade="all, delete-orphan", order_by="DeliveryNeighborhood.name",
    )
    __table_args__ = (
        db.UniqueConstraint(
            "restaurant_id", "name", name="uq_delivery_city_restaurant_name",
        ),
        CheckConstraint("length(trim(name)) > 0", name="ck_delivery_city_name_nonblank"),
        CheckConstraint(
            "default_fee_cents >= 0", name="ck_delivery_city_default_fee_nonnegative",
        ),
    )


class DeliveryNeighborhood(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    city_id = db.Column(
        db.Integer, db.ForeignKey("delivery_city.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    name = db.Column(db.String(100), nullable=False)
    fee_cents = db.Column(db.Integer, nullable=True)
    city = db.relationship("DeliveryCity", back_populates="neighborhoods")
    __table_args__ = (
        db.UniqueConstraint("city_id", "name", name="uq_delivery_neighborhood_city_name"),
        CheckConstraint(
            "length(trim(name)) > 0", name="ck_delivery_neighborhood_name_nonblank",
        ),
        CheckConstraint(
            "fee_cents IS NULL OR fee_cents >= 0",
            name="ck_delivery_neighborhood_fee_nonnegative",
        ),
    )


class Category(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    restaurant = db.relationship("Restaurant", back_populates="categories")
    products = db.relationship(
        "Product",
        back_populates="category",
        foreign_keys="Product.category_id",
    )
    __table_args__ = (
        db.UniqueConstraint("restaurant_id", "name"),
        Index(
            "uq_category_restaurant_id_id",
            "restaurant_id",
            "id",
            unique=True,
        ),
    )


class Product(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id"), nullable=False, index=True)
    category_id = db.Column(db.Integer, db.ForeignKey("category.id"), nullable=False, index=True)
    name = db.Column(db.String(MAX_PRODUCT_NAME_LENGTH), nullable=False)
    sort_order = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    description = db.Column(db.String(500), nullable=False, default="")
    price_cents = db.Column(db.Integer, nullable=False)
    image_url = db.Column(db.String(500), nullable=False, default="")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    is_available = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    is_featured = db.Column(db.Boolean, nullable=False, default=False)
    available_from = db.Column(db.DateTime(timezone=True), nullable=True)
    available_until = db.Column(db.DateTime(timezone=True), nullable=True)
    restaurant = db.relationship("Restaurant", back_populates="products")
    category = db.relationship(
        "Category",
        back_populates="products",
        foreign_keys=[category_id],
    )
    addons = db.relationship("ProductAddon", back_populates="product", cascade="all, delete-orphan")
    addon_groups = db.relationship("AddonGroup", secondary="addon_group_product", back_populates="products")
    combos = db.relationship("ComboItem", back_populates="product", cascade="all, delete-orphan")
    __table_args__ = (
        Index("uq_product_restaurant_id_id", "restaurant_id", "id", unique=True),
        ForeignKeyConstraint(
            ["restaurant_id", "category_id"],
            ["category.restaurant_id", "category.id"],
            name="fk_product_restaurant_category",
        ),
    )


class ProductReview(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id", ondelete="CASCADE"), nullable=False, index=True)
    product_id = db.Column(db.Integer, nullable=False, index=True)
    rating = db.Column(db.Integer, nullable=False)
    comment = db.Column(db.String(500), nullable=False, default="")
    status = db.Column(db.String(12), nullable=False, default="pending", server_default="pending")
    visitor_token_hash = db.Column(db.String(64), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    moderated_at = db.Column(db.DateTime(timezone=True), nullable=True)
    moderated_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    restaurant = db.relationship("Restaurant", foreign_keys=[restaurant_id])
    product = db.relationship("Product", foreign_keys=[product_id])
    moderator = db.relationship("User", foreign_keys=[moderated_by_user_id])
    __table_args__ = (
        ForeignKeyConstraint(
            ["restaurant_id", "product_id"],
            ["product.restaurant_id", "product.id"],
            name="fk_product_review_restaurant_product",
            ondelete="CASCADE",
        ),
        db.UniqueConstraint("product_id", "visitor_token_hash", name="uq_product_review_visitor_once"),
        CheckConstraint("rating BETWEEN 1 AND 5", name="ck_product_review_rating_range"),
        CheckConstraint("status IN ('pending', 'published', 'hidden')", name="ck_product_review_status"),
        CheckConstraint("length(comment) <= 500", name="ck_product_review_comment_length"),
        CheckConstraint("length(visitor_token_hash) = 64", name="ck_product_review_visitor_hash_length"),
        Index("ix_product_review_restaurant_status_created", "restaurant_id", "status", "created_at"),
        Index("ix_product_review_product_status_created", "product_id", "status", "created_at"),
        Index("ix_product_review_visitor_created", "visitor_token_hash", "created_at"),
    )


class ProductAddon(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id"), nullable=True, index=True)
    group_id = db.Column(db.Integer, db.ForeignKey("addon_group.id", ondelete="CASCADE"), nullable=True, index=True)
    name = db.Column(db.String(80), nullable=False)
    price_cents = db.Column(db.Integer, nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    product = db.relationship("Product", back_populates="addons")
    group = db.relationship("AddonGroup", back_populates="options")


addon_group_product = db.Table(
    "addon_group_product",
    db.Column("group_id", db.Integer, db.ForeignKey("addon_group.id", ondelete="CASCADE"), primary_key=True),
    db.Column("product_id", db.Integer, db.ForeignKey("product.id", ondelete="CASCADE"), primary_key=True, index=True),
)


class AddonGroup(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    description = db.Column(db.String(250), nullable=False, default="")
    min_choices = db.Column(db.Integer, nullable=False, default=0)
    max_choices = db.Column(db.Integer, nullable=False, default=1)
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    options = db.relationship("ProductAddon", back_populates="group", cascade="all, delete-orphan")
    products = db.relationship("Product", secondary=addon_group_product, back_populates="addon_groups")
    __table_args__ = (CheckConstraint("min_choices >= 0 AND max_choices >= min_choices AND max_choices <= 20", name="ck_addon_group_choice_limits"),)


class Combo(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id", ondelete="CASCADE"), nullable=False, index=True)
    category_id = db.Column(db.Integer, db.ForeignKey("category.id"), nullable=False, index=True)
    name = db.Column(db.String(255), nullable=False)
    description = db.Column(db.String(500), nullable=False, default="")
    image_url = db.Column(db.String(500), nullable=False, default="")
    reference_price_cents = db.Column(db.Integer, nullable=True)
    price_cents = db.Column(db.Integer, nullable=False)
    is_available = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    components = db.relationship("ComboItem", back_populates="combo", cascade="all, delete-orphan", order_by="ComboItem.id")
    category = db.relationship("Category", foreign_keys=[category_id])
    __table_args__ = (
        CheckConstraint("price_cents > 0", name="ck_combo_price_positive"),
        CheckConstraint("reference_price_cents IS NULL OR reference_price_cents >= price_cents", name="ck_combo_reference_price_valid"),
        ForeignKeyConstraint(["restaurant_id", "category_id"], ["category.restaurant_id", "category.id"], name="fk_combo_restaurant_category"),
    )

    @property
    def available_for_order(self):
        return self.is_active and self.is_available and all(
            item.product.is_active and item.product.is_available
            for item in self.components
        )


class ComboItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    combo_id = db.Column(db.Integer, db.ForeignKey("combo.id", ondelete="CASCADE"), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id"), nullable=False, index=True)
    quantity = db.Column(db.Integer, nullable=False, default=1)
    combo = db.relationship("Combo", back_populates="components")
    product = db.relationship("Product", back_populates="combos")
    __table_args__ = (CheckConstraint("quantity BETWEEN 1 AND 99", name="ck_combo_item_quantity"),)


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
        Index(
            "uq_subscription_restaurant_id_id",
            "restaurant_id",
            "id",
            unique=True,
        ),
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
    provider_id = db.Column(db.String(100), unique=True, nullable=True, index=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id"), nullable=False, index=True)
    subscription_id = db.Column(db.Integer, db.ForeignKey("subscription.id"), nullable=True)
    amount_cents = db.Column(db.Integer, nullable=False)
    currency = db.Column(db.String(8), nullable=False, default="BRL")
    status = db.Column(db.String(30), nullable=False)
    approved_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    restaurant = db.relationship("Restaurant", back_populates="payments")
    subscription = db.relationship(
        "Subscription",
        foreign_keys=[subscription_id],
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["restaurant_id", "subscription_id"],
            ["subscription.restaurant_id", "subscription.id"],
            name="fk_payment_restaurant_subscription",
        ),
    )


class Coupon(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id"), nullable=False, index=True)
    code = db.Column(db.String(40), nullable=False)
    discount_percent = db.Column(db.Integer, nullable=False)
    name = db.Column(db.String(100), nullable=False, default="")
    description = db.Column(db.String(300), nullable=False, default="")
    discount_type = db.Column(db.String(12), nullable=False, default="percent")
    discount_value = db.Column(db.Integer, nullable=False, default=0)
    minimum_order_cents = db.Column(db.Integer, nullable=False, default=0)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    starts_at = db.Column(db.DateTime(timezone=True), nullable=True)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=True)
    max_uses = db.Column(db.Integer, nullable=True)
    uses_count = db.Column(db.Integer, nullable=False, default=0)
    eligible_product_ids = db.Column(db.Text, nullable=False, default="[]")
    eligible_category_ids = db.Column(db.Text, nullable=False, default="[]")
    restaurant = db.relationship("Restaurant", back_populates="coupons")
    orders = db.relationship("Order", back_populates="coupon")
    __table_args__ = (
        db.UniqueConstraint("restaurant_id", "code", name="uq_coupon_restaurant_code"),
        Index("uq_coupon_restaurant_code_ci", "restaurant_id", func.lower(code), unique=True),
        Index("uq_coupon_restaurant_id_id", "restaurant_id", "id", unique=True),
        CheckConstraint("discount_type IN ('percent', 'fixed')", name="ck_coupon_discount_type"),
        CheckConstraint("discount_percent BETWEEN 0 AND 90", name="ck_coupon_legacy_percent"),
        CheckConstraint("discount_value >= 0 AND minimum_order_cents >= 0 AND uses_count >= 0", name="ck_coupon_values_nonnegative"),
        CheckConstraint("max_uses IS NULL OR max_uses > 0", name="ck_coupon_max_uses_positive"),
        CheckConstraint("discount_type != 'percent' OR discount_value = 0 OR discount_value BETWEEN 1 AND 90", name="ck_coupon_percent_value"),
        CheckConstraint("discount_type != 'fixed' OR discount_value > 0", name="ck_coupon_fixed_value"),
    )


class Promotion(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id", ondelete="CASCADE"), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.String(300), nullable=False, default="")
    product_id = db.Column(db.Integer, nullable=True)
    category_id = db.Column(db.Integer, nullable=True)
    discount_type = db.Column(db.String(16), nullable=False)
    discount_value = db.Column(db.Integer, nullable=False)
    starts_at = db.Column(db.DateTime(timezone=True), nullable=False)
    ends_at = db.Column(db.DateTime(timezone=True), nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    product = db.relationship("Product", foreign_keys=[product_id])
    category = db.relationship("Category", foreign_keys=[category_id])
    __table_args__ = (
        ForeignKeyConstraint(["restaurant_id", "product_id"], ["product.restaurant_id", "product.id"], name="fk_promotion_restaurant_product"),
        ForeignKeyConstraint(["restaurant_id", "category_id"], ["category.restaurant_id", "category.id"], name="fk_promotion_restaurant_category"),
        CheckConstraint("(product_id IS NULL) != (category_id IS NULL)", name="ck_promotion_one_target"),
        CheckConstraint("discount_type IN ('percent', 'fixed_price')", name="ck_promotion_discount_type"),
        CheckConstraint("discount_value > 0", name="ck_promotion_discount_value_positive"),
        CheckConstraint("ends_at > starts_at", name="ck_promotion_period_order"),
        CheckConstraint("discount_type != 'percent' OR discount_value <= 90", name="ck_promotion_percent_max"),
        CheckConstraint("discount_type != 'fixed_price' OR product_id IS NOT NULL", name="ck_promotion_fixed_product_only"),
        Index("ix_promotion_restaurant_product_period", "restaurant_id", "product_id", "is_active", "starts_at", "ends_at"),
        Index("ix_promotion_restaurant_category_period", "restaurant_id", "category_id", "is_active", "starts_at", "ends_at"),
    )


class PromotionBanner(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id", ondelete="CASCADE"), nullable=False, index=True)
    title = db.Column(db.String(120), nullable=False)
    description = db.Column(db.String(300), nullable=False, default="")
    image_url = db.Column(db.String(500), nullable=False)
    action_url = db.Column(db.String(500), nullable=False, default="")
    starts_at = db.Column(db.DateTime(timezone=True), nullable=True)
    ends_at = db.Column(db.DateTime(timezone=True), nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    __table_args__ = (
        CheckConstraint("length(trim(title)) > 0", name="ck_promotion_banner_title_nonblank"),
        CheckConstraint("ends_at IS NULL OR starts_at IS NULL OR ends_at > starts_at", name="ck_promotion_banner_period_order"),
        Index("ix_promotion_banner_restaurant_active_order", "restaurant_id", "is_active", "sort_order", "id"),
    )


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


class Order(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id"), nullable=False, index=True)
    idempotency_key = db.Column(db.String(36), unique=True, nullable=True)
    customer_name = db.Column(db.String(120), nullable=False)
    customer_phone = db.Column(db.String(30), nullable=False)
    fulfillment = db.Column(db.String(20), nullable=False)
    address = db.Column(db.String(250), nullable=False, default="")
    payment_method = db.Column(db.String(30), nullable=False)
    notes = db.Column(db.String(500), nullable=False, default="")
    delivery_city = db.Column(db.String(100), nullable=True)
    delivery_neighborhood = db.Column(db.String(100), nullable=True)
    items_json = db.Column(db.Text, nullable=False)
    subtotal_cents = db.Column(db.Integer, nullable=False)
    delivery_fee_cents = db.Column(db.Integer, nullable=False, default=0)
    total_cents = db.Column(db.Integer, nullable=False)
    discount_cents = db.Column(db.Integer, nullable=False, default=0)
    coupon_id = db.Column(db.Integer, nullable=True)
    coupon_code = db.Column(db.String(40), nullable=False, default="")
    coupon_use_reserved = db.Column(db.Boolean, nullable=False, default=False)
    status = db.Column(db.String(30), nullable=False, default="Aguardando confirmação")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    restaurant = db.relationship("Restaurant", back_populates="orders")
    coupon = db.relationship("Coupon", back_populates="orders")
    __table_args__ = (
        ForeignKeyConstraint(["restaurant_id", "coupon_id"], ["coupon.restaurant_id", "coupon.id"], name="fk_order_restaurant_coupon"),
        Index("ix_order_restaurant_coupon_status", "restaurant_id", "coupon_id", "status"),
    )

    @property
    def items(self):
        return json.loads(self.items_json or "[]")


class AnalyticsEvent(db.Model):
    """Minimal, tenant-scoped public-menu interaction event."""
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey("restaurant.id", ondelete="CASCADE"), nullable=False)
    event_type = db.Column(db.String(24), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id", ondelete="SET NULL"), nullable=True)
    category_id = db.Column(db.Integer, db.ForeignKey("category.id", ondelete="SET NULL"), nullable=True)
    dedupe_key = db.Column(db.String(100), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        db.UniqueConstraint("restaurant_id", "dedupe_key", name="uq_analytics_restaurant_dedupe"),
        Index("ix_analytics_restaurant_type_created", "restaurant_id", "event_type", "created_at"),
        Index("ix_analytics_restaurant_product_created", "restaurant_id", "product_id", "created_at"),
        Index("ix_analytics_restaurant_category_created", "restaurant_id", "category_id", "created_at"),
        CheckConstraint("event_type IN ('menu_view', 'product_view', 'category_view', 'cart_add', 'quote_started')", name="ck_analytics_event_type"),
    )


@login_manager.user_loader
def load_user(user_id):
    try:
        user = db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        return None
    if not user or not user.is_active:
        return None
    if user.role == "superadmin":
        return user if user.restaurant_id is None else None
    if user.role != "restaurant" or not user.restaurant_id or not user.restaurant:
        return None
    return user
