import importlib.util
import unittest
from pathlib import Path
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable
from app.models import Coupon, Order, Promotion, PromotionBanner

PATH = Path(__file__).parents[1] / "migrations" / "versions" / "b4d6e8f20a31_promotions_coupons_and_banners.py"
SPEC = importlib.util.spec_from_file_location("offers_migration", PATH)
MIGRATION = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(MIGRATION)

class OffersMigrationTests(unittest.TestCase):
    def test_new_model_ddl_compiles_for_postgresql(self):
        for model in (Coupon, Promotion, PromotionBanner, Order):
            sql = str(CreateTable(model.__table__).compile(dialect=postgresql.dialect()))
            self.assertIn("CREATE TABLE", sql)

    def setUp(self):
        self.engine = create_engine("sqlite://")
        with self.engine.begin() as c:
            c.execute(text("CREATE TABLE restaurant (id INTEGER PRIMARY KEY)"))
            c.execute(text("CREATE TABLE category (id INTEGER PRIMARY KEY, restaurant_id INTEGER NOT NULL, name VARCHAR(80), UNIQUE(restaurant_id,id))"))
            c.execute(text("CREATE TABLE product (id INTEGER PRIMARY KEY, restaurant_id INTEGER NOT NULL, category_id INTEGER NOT NULL, name VARCHAR(255), UNIQUE(restaurant_id,id))"))
            c.execute(text("CREATE TABLE coupon (id INTEGER PRIMARY KEY, restaurant_id INTEGER NOT NULL, code VARCHAR(40) NOT NULL, discount_percent INTEGER NOT NULL, is_active BOOLEAN NOT NULL, expires_at DATETIME, FOREIGN KEY(restaurant_id) REFERENCES restaurant(id), UNIQUE(restaurant_id,code))"))
            c.execute(text("CREATE TABLE \"order\" (id INTEGER PRIMARY KEY, restaurant_id INTEGER NOT NULL, idempotency_key VARCHAR(36), customer_name VARCHAR(120), customer_phone VARCHAR(30), fulfillment VARCHAR(20), address VARCHAR(250), payment_method VARCHAR(30), notes VARCHAR(500), delivery_city VARCHAR(100), delivery_neighborhood VARCHAR(100), items_json TEXT, subtotal_cents INTEGER, delivery_fee_cents INTEGER, total_cents INTEGER, discount_cents INTEGER, status VARCHAR(30), created_at DATETIME, FOREIGN KEY(restaurant_id) REFERENCES restaurant(id))"))
            c.execute(text("INSERT INTO restaurant VALUES (1)")); c.execute(text("INSERT INTO category VALUES (1,1,'C')")); c.execute(text("INSERT INTO product VALUES (1,1,1,'P')")); c.execute(text("INSERT INTO coupon VALUES (1,1,'SAVE',10,1,NULL)"))
            c.execute(text("INSERT INTO \"order\" (id,restaurant_id,customer_name,customer_phone,fulfillment,payment_method,items_json,subtotal_cents,total_cents,status,created_at) VALUES (1,1,'A','11999999999','pickup','Pix','[]',100,100,'Aguardando confirmação','2026-01-01')"))
    def tearDown(self): self.engine.dispose()
    def _run(self, fn):
        with self.engine.begin() as c:
            with Operations.context(MigrationContext.configure(c)): fn()
    def test_upgrade_downgrade_preserves_existing_coupon_and_order(self):
        self._run(MIGRATION.upgrade)
        with self.engine.connect() as c:
            self.assertEqual(c.execute(text("SELECT discount_percent,discount_value FROM coupon WHERE id=1")).one(), (10,10))
            self.assertEqual(c.execute(text('SELECT customer_name,total_cents FROM "order" WHERE id=1')).one(), ('A',100))
            self.assertIn("promotion", inspect(c).get_table_names())
        self._run(MIGRATION.downgrade)
        with self.engine.connect() as c:
            self.assertNotIn("promotion", inspect(c).get_table_names())
            self.assertEqual(c.execute(text("SELECT discount_percent FROM coupon WHERE id=1")).scalar_one(),10)
