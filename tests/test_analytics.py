import unittest
import uuid
from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Column, Integer, MetaData, Table, create_engine, inspect
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateTable

from app import create_app
from app.analytics import dashboard_stats
from app.extensions import db
from app.models import AnalyticsEvent, Category, Plan, Product, Restaurant, User
from app.seed import seed_initial_data


class MenuAnalyticsTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app({
            "TESTING": True,
            "SECRET_KEY": "analytics-test-secret-key-at-least-32-characters",
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "WTF_CSRF_ENABLED": False,
        })
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        seed_initial_data(self.app)
        self.restaurant = Restaurant.query.filter_by(slug="restaurante-demo").one()
        self.category = Category(restaurant_id=self.restaurant.id, name="Lanches")
        db.session.add(self.category)
        db.session.flush()
        self.product = Product(
            restaurant_id=self.restaurant.id, category_id=self.category.id,
            name="Hambúrguer", price_cents=2500, image_url="https://img.example.test/h.png",
        )
        self.manager = User(
            email="analytics@example.test", password="Correct-Horse-Battery-2",
            role="restaurant", restaurant_id=self.restaurant.id,
        )
        self.admin = User(
            email="analytics-admin@example.test", password="Correct-Horse-Battery-3",
            role="superadmin",
        )
        db.session.add_all([self.product, self.manager, self.admin])
        db.session.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        db.engine.dispose()
        self.context.pop()

    def login(self):
        return self.client.post("/entrar", data={
            "email": "analytics@example.test", "password": "Correct-Horse-Battery-2",
        })

    def test_public_menu_view_is_recorded_once_per_session_window(self):
        self.client.get(f"/{self.restaurant.slug}")
        self.client.get(f"/{self.restaurant.slug}")
        rows = AnalyticsEvent.query.filter_by(
            restaurant_id=self.restaurant.id, event_type="menu_view",
        ).all()
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0].product_id)

    def test_invalid_and_cross_tenant_events_are_rejected(self):
        other = Restaurant(
            name="Outro", slug="outro-analytics", plan_id=self.restaurant.plan_id,
            access_override="free",
        )
        db.session.add(other)
        db.session.flush()
        other_category = Category(restaurant_id=other.id, name="Outra categoria")
        db.session.add(other_category)
        db.session.flush()
        other_product = Product(
            restaurant_id=other.id, category_id=other_category.id,
            name="Outro produto", price_cents=500,
        )
        db.session.add(other_product)
        db.session.commit()
        response = self.client.post(
            f"/api/restaurantes/{self.restaurant.slug}/analytics",
            json={"event_type": "product_view", "event_id": str(uuid.uuid4()),
                  "product_id": other_product.id},
        )
        invalid = self.client.post(
            f"/api/restaurantes/{self.restaurant.slug}/analytics",
            json={"event_type": "menu_view", "event_id": str(uuid.uuid4())},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(AnalyticsEvent.query.count(), 0)

    def test_automated_user_agents_are_filtered(self):
        response = self.client.post(
            f"/api/restaurantes/{self.restaurant.slug}/analytics",
            json={"event_type": "quote_started", "event_id": str(uuid.uuid4())},
            headers={"User-Agent": "ExampleBot/1.0"},
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(AnalyticsEvent.query.count(), 0)

    def test_interactions_are_deduplicated_and_validated(self):
        event_id = str(uuid.uuid4())
        url = f"/api/restaurantes/{self.restaurant.slug}/analytics"
        payload = {"event_type": "cart_add", "event_id": event_id,
                   "product_id": self.product.id}
        self.assertEqual(self.client.post(url, json=payload).status_code, 202)
        self.assertEqual(self.client.post(url, json=payload).status_code, 202)
        self.assertEqual(AnalyticsEvent.query.filter_by(event_type="cart_add").count(), 1)
        product_response = self.client.post(url, json={
            "event_type": "product_view", "event_id": str(uuid.uuid4()),
            "product_id": self.product.id,
        })
        quote_response = self.client.post(url, json={
            "event_type": "quote_started", "event_id": str(uuid.uuid4()),
        })
        self.assertEqual(product_response.status_code, 202)
        self.assertEqual(quote_response.status_code, 202)
        category_response = self.client.post(url, json={
            "event_type": "category_view", "event_id": str(uuid.uuid4()),
            "category_id": self.category.id,
        })
        self.assertEqual(category_response.status_code, 202)

    def test_dashboard_requires_restaurant_authentication(self):
        response = self.client.get("/painel/estatisticas")
        self.assertEqual(response.status_code, 302)
        self.client.post("/entrar", data={
            "email": "analytics-admin@example.test", "password": "Correct-Horse-Battery-3",
        })
        self.assertEqual(self.client.get("/painel/estatisticas").status_code, 403)

    def test_dashboard_isolated_to_logged_in_restaurant(self):
        other = Restaurant(
            name="Outro", slug="outro-analytics", plan_id=self.restaurant.plan_id,
            access_override="free",
        )
        db.session.add(other)
        db.session.flush()
        db.session.add(AnalyticsEvent(restaurant_id=other.id, event_type="menu_view"))
        db.session.commit()
        self.login()
        response = self.client.get("/painel/estatisticas")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Estat\xc3\xadsticas", response.data)
        self.assertEqual(dashboard_stats(self.restaurant.id)["total_views"], 0)

    def test_daily_periods_previous_period_and_rankings_use_real_events(self):
        now = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
        self.restaurant_two = Restaurant(
            name="Outro", slug="outro-analytics", plan_id=self.restaurant.plan_id,
            access_override="free",
        )
        db.session.add(self.restaurant_two)
        db.session.flush()
        other_category = Category(restaurant_id=self.restaurant_two.id, name="Outra")
        db.session.add(other_category)
        db.session.flush()
        product_two = Product(
            restaurant_id=self.restaurant_two.id, category_id=other_category.id,
            name="Produto privado", price_cents=100,
        )
        db.session.add(product_two)
        db.session.flush()
        rows = [
            AnalyticsEvent(restaurant_id=self.restaurant.id, event_type="menu_view", created_at=now - timedelta(days=1)),
            AnalyticsEvent(restaurant_id=self.restaurant.id, event_type="menu_view", created_at=now - timedelta(days=3)),
            AnalyticsEvent(restaurant_id=self.restaurant.id, event_type="menu_view", created_at=now - timedelta(days=8)),
            AnalyticsEvent(restaurant_id=self.restaurant.id, event_type="menu_view", created_at=now - timedelta(days=35)),
            AnalyticsEvent(restaurant_id=self.restaurant.id, event_type="product_view", product_id=self.product.id, created_at=now - timedelta(days=1)),
            AnalyticsEvent(restaurant_id=self.restaurant.id, event_type="cart_add", product_id=self.product.id, created_at=now - timedelta(days=1)),
            AnalyticsEvent(restaurant_id=self.restaurant.id, event_type="category_view", category_id=self.category.id, created_at=now - timedelta(days=1)),
            AnalyticsEvent(restaurant_id=self.restaurant_two.id, event_type="menu_view", created_at=now - timedelta(days=1)),
        ]
        db.session.add_all(rows)
        db.session.commit()
        stats = dashboard_stats(self.restaurant.id, days=7, now=now)
        self.assertEqual(stats["total_views"], 4)
        self.assertEqual(stats["recent_views"], 2)
        self.assertEqual(stats["previous_views"], 1)
        self.assertEqual(stats["comparison_percent"], 100.0)
        self.assertEqual(len(stats["daily"]), 7)
        self.assertEqual(sum(day["views"] for day in stats["daily"]), 2)
        self.assertEqual(stats["product_views"][0]["name"], self.product.name)
        self.assertEqual(stats["cart_adds"][0]["events"], 1)
        self.assertEqual(stats["categories"][0]["share"], 100.0)
        monthly = dashboard_stats(self.restaurant.id, days=30, now=now)
        self.assertEqual(len(monthly["daily"]), 30)
        self.assertEqual(monthly["recent_views"], 3)
        self.assertEqual(monthly["previous_views"], 1)
        self.assertEqual(monthly["comparison_percent"], 200.0)

    def test_analytics_table_ddl_compiles_for_sqlite_and_postgresql(self):
        for dialect in (sqlite.dialect(), postgresql.dialect()):
            ddl = str(CreateTable(AnalyticsEvent.__table__).compile(dialect=dialect))
            self.assertIn("analytics_event", ddl)
            self.assertIn("restaurant_id", ddl)

    def test_analytics_migration_up_and_down_on_sqlite(self):
        migration_file = Path(__file__).parents[1] / "migrations" / "versions" / "e7a2c4d91f30_menu_analytics_events.py"
        spec = importlib.util.spec_from_file_location("analytics_migration", migration_file)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = create_engine("sqlite://")
        connection = engine.connect()
        metadata = MetaData()
        for table_name in ("restaurant", "product", "category"):
            Table(table_name, metadata, Column("id", Integer, primary_key=True))
        metadata.create_all(connection)
        try:
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
            self.assertTrue(inspect(connection).has_table("analytics_event"))
            with Operations.context(MigrationContext.configure(connection)):
                migration.downgrade()
            self.assertFalse(inspect(connection).has_table("analytics_event"))
        finally:
            connection.close()
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
