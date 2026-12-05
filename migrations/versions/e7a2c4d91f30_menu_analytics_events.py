"""Store privacy-minimal, tenant-scoped menu analytics events."""
from alembic import op
import sqlalchemy as sa


revision = "e7a2c4d91f30"
down_revision = "c42e7a19b603"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "analytics_event",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("restaurant_id", sa.Integer(), sa.ForeignKey("restaurant.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_type", sa.String(length=24), nullable=False),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("product.id", ondelete="SET NULL"), nullable=True),
        sa.Column("category_id", sa.Integer(), sa.ForeignKey("category.id", ondelete="SET NULL"), nullable=True),
        sa.Column("dedupe_key", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "event_type IN ('menu_view', 'product_view', 'category_view', 'cart_add', 'quote_started')",
            name="ck_analytics_event_type",
        ),
        sa.UniqueConstraint("restaurant_id", "dedupe_key", name="uq_analytics_restaurant_dedupe"),
    )
    op.create_index(
        "ix_analytics_restaurant_type_created", "analytics_event",
        ["restaurant_id", "event_type", "created_at"],
    )
    op.create_index(
        "ix_analytics_restaurant_product_created", "analytics_event",
        ["restaurant_id", "product_id", "created_at"],
    )
    op.create_index(
        "ix_analytics_restaurant_category_created", "analytics_event",
        ["restaurant_id", "category_id", "created_at"],
    )


def downgrade():
    op.drop_index("ix_analytics_restaurant_category_created", table_name="analytics_event")
    op.drop_index("ix_analytics_restaurant_product_created", table_name="analytics_event")
    op.drop_index("ix_analytics_restaurant_type_created", table_name="analytics_event")
    op.drop_table("analytics_event")
