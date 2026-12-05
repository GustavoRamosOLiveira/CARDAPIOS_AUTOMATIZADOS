"""Add moderated, tenant-scoped product reviews."""
from alembic import op
import sqlalchemy as sa


revision = "c7f2a91d4e60"
down_revision = "f4a91c2d7e60"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "product_review",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("restaurant_id", sa.Integer(), sa.ForeignKey("restaurant.id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("comment", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=12), nullable=False, server_default="pending"),
        sa.Column("visitor_token_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("moderated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("moderated_by_user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
        sa.ForeignKeyConstraint(
            ["restaurant_id", "product_id"], ["product.restaurant_id", "product.id"],
            name="fk_product_review_restaurant_product", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("product_id", "visitor_token_hash", name="uq_product_review_visitor_once"),
        sa.CheckConstraint("rating BETWEEN 1 AND 5", name="ck_product_review_rating_range"),
        sa.CheckConstraint("status IN ('pending', 'published', 'hidden')", name="ck_product_review_status"),
        sa.CheckConstraint("length(comment) <= 500", name="ck_product_review_comment_length"),
        sa.CheckConstraint("length(visitor_token_hash) = 64", name="ck_product_review_visitor_hash_length"),
    )
    op.create_index("ix_product_review_restaurant_id", "product_review", ["restaurant_id"])
    op.create_index("ix_product_review_product_id", "product_review", ["product_id"])
    op.create_index("ix_product_review_restaurant_status_created", "product_review", ["restaurant_id", "status", "created_at"])
    op.create_index("ix_product_review_product_status_created", "product_review", ["product_id", "status", "created_at"])
    op.create_index("ix_product_review_visitor_created", "product_review", ["visitor_token_hash", "created_at"])


def downgrade():
    op.drop_index("ix_product_review_visitor_created", table_name="product_review")
    op.drop_index("ix_product_review_product_status_created", table_name="product_review")
    op.drop_index("ix_product_review_restaurant_status_created", table_name="product_review")
    op.drop_index("ix_product_review_product_id", table_name="product_review")
    op.drop_index("ix_product_review_restaurant_id", table_name="product_review")
    op.drop_table("product_review")
