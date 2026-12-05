import importlib.util
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from app import create_app
from app.extensions import db
from app.models import AuditLog, Payment, Plan, Restaurant, Subscription, User
from app.seed import seed_initial_data


MIGRATION_PATH = Path(__file__).parents[1] / "migrations" / "versions" / "f4a91c2d7e60_manual_financial_payments.py"
SPEC = importlib.util.spec_from_file_location("manual_financial_payments_migration", MIGRATION_PATH)
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)


class FinanceDashboardTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app({
            "TESTING": True,
            "SECRET_KEY": "finance-dashboard-tests-secret-key-123",
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "WTF_CSRF_ENABLED": False,
        })
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        seed_initial_data(self.app)
        self.plan = Plan.query.filter_by(slug="basic").one()
        self.restaurant = Restaurant.query.filter_by(slug="restaurante-demo").one()
        self.restaurant.access_override = None
        self.admin = User(email="finance-admin@example.test", password="Finance-Admin-Password-1", role="superadmin")
        self.manager = User(email="finance-manager@example.test", password="Finance-Manager-Password-1", role="restaurant", restaurant_id=self.restaurant.id)
        db.session.add_all([self.admin, self.manager])
        db.session.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        db.engine.dispose()
        self.context.pop()

    def login(self, email, password):
        return self.client.post("/entrar", data={"email": email, "password": password})

    def test_finance_routes_require_superadmin(self):
        self.assertEqual(self.client.get("/admin/financeiro").status_code, 302)
        self.login(self.manager.email, "Finance-Manager-Password-1")
        self.assertEqual(self.client.get("/admin/financeiro").status_code, 403)
        self.assertEqual(self.client.post("/admin/financeiro/pagamentos", data={}).status_code, 403)
        self.client.post("/sair")
        self.login(self.admin.email, "Finance-Admin-Password-1")
        response = self.client.get("/admin/financeiro")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Financeiro".encode(), response.data)
        self.assertEqual(self.client.get("/admin/pagamentos").status_code, 302)

    @patch("app.admin._today_local", return_value=date(2026, 12, 5))
    def test_received_revenue_excludes_pending_and_future_forecast(self, _today):
        now = datetime(2026, 12, 4, 15, tzinfo=timezone.utc)
        sub = Subscription(restaurant_id=self.restaurant.id, plan_id=self.plan.id, amount_cents=2000, status="authorized", external_reference="finance-revenue-sub")
        db.session.add(sub)
        db.session.flush()
        db.session.add_all([
            Payment(provider_id="finance-paid-dec", restaurant_id=self.restaurant.id, subscription_id=sub.id, amount_cents=2500, currency="BRL", status="approved", approved_at=now),
            Payment(provider_id="finance-paid-nov", restaurant_id=self.restaurant.id, subscription_id=sub.id, amount_cents=1700, currency="BRL", status="approved", approved_at=datetime(2026, 11, 15, tzinfo=timezone.utc)),
            Payment(provider_id="finance-still-pending", restaurant_id=self.restaurant.id, subscription_id=sub.id, amount_cents=9000, currency="BRL", status="pending"),
        ])
        db.session.commit()
        self.login(self.admin.email, "Finance-Admin-Password-1")
        response = self.client.get("/admin/financeiro")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"R$ 25,00", response.data)
        self.assertIn(b"R$ 42,00", response.data)
        self.assertIn(b"indispon\xc3\xadvel", response.data)
        self.assertIn(b"R$ 90,00", response.data)  # pending value is listed, not counted as received

    def test_manual_payment_validation_recording_and_audit(self):
        self.login(self.admin.email, "Finance-Admin-Password-1")
        response = self.client.post("/admin/financeiro/pagamentos", data={
            "restaurant_id": str(self.restaurant.id), "amount": "87,50", "paid_on": "2026-12-01",
        })
        self.assertEqual(response.status_code, 302)
        payment = Payment.query.one()
        self.assertIsNone(payment.provider_id)
        self.assertEqual(payment.amount_cents, 8750)
        self.assertEqual(payment.status, "approved")
        self.assertIsNone(payment.subscription_id)
        self.assertIsNone(self.restaurant.subscription_due_date)
        record = AuditLog.query.filter_by(action="financial.payment.recorded").one()
        self.assertEqual(record.actor_id, self.admin.id)
        self.assertEqual(record.restaurant_id, self.restaurant.id)
        self.assertIn(b"Manual", self.client.get("/admin/financeiro").data)
        invalid = self.client.post("/admin/financeiro/pagamentos", data={
            "restaurant_id": str(self.restaurant.id), "amount": "0.001", "paid_on": "2026-12-01",
        })
        self.assertEqual(invalid.status_code, 400)
        with patch("app.admin._today_local", return_value=date(2026, 12, 1)):
            future = self.client.post("/admin/financeiro/pagamentos", data={
                "restaurant_id": str(self.restaurant.id), "amount": "10.00", "paid_on": "2026-12-02",
            })
        self.assertEqual(future.status_code, 400)
        self.assertEqual(Payment.query.count(), 1)

    def test_subscription_filters_due_dates_and_block_controls_keep_existing_data(self):
        self.restaurant.subscription_due_date = date(2026, 12, 4)
        db.session.commit()
        self.login(self.admin.email, "Finance-Admin-Password-1")
        with patch("app.admin._today_local", return_value=date(2026, 12, 5)):
            overdue = self.client.get("/admin/financeiro?status=overdue")
            self.assertEqual(overdue.status_code, 200)
            self.assertIn(self.restaurant.name.encode(), overdue.data)
            self.assertIn(b"Vencida", overdue.data)
            blocked = self.client.post(f"/admin/restaurantes/{self.restaurant.id}/bloquear", data={"reason": "Teste"})
            self.assertEqual(blocked.status_code, 302)
            self.assertEqual(self.restaurant.access_override, "blocked")
            self.assertEqual(self.client.get("/admin/financeiro?status=blocked").status_code, 200)
            self.assertEqual(self.client.post(f"/admin/restaurantes/{self.restaurant.id}/desbloquear").status_code, 302)
            self.assertIsNone(self.restaurant.access_override)
        self.assertEqual(self.restaurant.subscription_due_date, date(2026, 12, 4))


class ManualPaymentMigrationTests(unittest.TestCase):
    def test_payment_table_ddl_compiles_for_postgresql(self):
        ddl = str(CreateTable(Payment.__table__).compile(dialect=postgresql.dialect()))
        self.assertIn("CREATE TABLE payment", ddl)
        self.assertIn("provider_id VARCHAR(100)", ddl)
        self.assertNotIn("provider_id VARCHAR(100) NOT NULL", ddl)

    def setUp(self):
        self.engine = create_engine("sqlite://")
        with self.engine.begin() as connection:
            connection.execute(text("CREATE TABLE payment (id INTEGER PRIMARY KEY, provider_id VARCHAR(100) NOT NULL UNIQUE)"))
            connection.execute(text("INSERT INTO payment (id, provider_id) VALUES (1, 'provider-existing')"))

    def tearDown(self):
        self.engine.dispose()

    def _run(self, operation):
        with self.engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                operation()

    def test_reversible_migration_preserves_existing_and_manual_payment_rows(self):
        self._run(MIGRATION.upgrade)
        self.assertTrue(inspect(self.engine).get_columns("payment")[1]["nullable"])
        with self.engine.begin() as connection:
            connection.execute(text("INSERT INTO payment (id, provider_id) VALUES (2, NULL)"))
        self._run(MIGRATION.downgrade)
        self.assertFalse(inspect(self.engine).get_columns("payment")[1]["nullable"])
        with self.engine.connect() as connection:
            self.assertEqual(connection.execute(text("SELECT provider_id FROM payment WHERE id=1")).scalar_one(), "provider-existing")
            self.assertEqual(connection.execute(text("SELECT provider_id FROM payment WHERE id=2")).scalar_one(), "manual-downgrade:2")


if __name__ == "__main__":
    unittest.main()
