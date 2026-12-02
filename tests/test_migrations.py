import tempfile
import unittest
from pathlib import Path

from sqlalchemy import inspect, text

from app import create_app
from app.extensions import db
from app.models import Order, Payment, Plan, ProductAddon, Subscription


class SaaSMigrationTestCase(unittest.TestCase):
    def test_tenant_delivery_and_price_migration_preserves_existing_records(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = (Path(temp_dir) / "migration-test.db").as_posix()
            app = create_app({
                "TESTING": True,
                "SECRET_KEY": "migration-test-secret-key-at-least-32",
                "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path}",
            })
            try:
                runner = app.test_cli_runner()
                base = runner.invoke(args=["db", "upgrade", "e4b7c9d2a610"])
                self.assertEqual(base.exit_code, 0, f"{base.output}\n{base.exception!r}")

                with app.app_context():
                    with db.engine.begin() as connection:
                        connection.execute(text(
                            "INSERT INTO plan "
                            "(id, slug, name, price_cents, product_limit, category_limit, "
                            "features_json, is_active) VALUES "
                            "(1, 'basic', 'Básico', 1990, 30, 5, '{}', 1), "
                            "(2, 'professional', 'Profissional', 3900, NULL, NULL, '{}', 1), "
                            "(3, 'premium', 'Premium', 4900, NULL, NULL, '{}', 1)"
                        ))
                        connection.execute(text(
                            "INSERT INTO restaurant "
                            "(id, name, slug, phone, contact_email, description, address, "
                            "is_active, access_override, courtesy, plan_id, theme_json, "
                            "opening_hours, delivery_fee_cents, created_at, trial_started_at, "
                            "trial_ends_at) VALUES "
                            "(1, 'Restaurante histórico', 'restaurante-historico', '', '', "
                            "'', '', 1, NULL, 0, 1, '{}', '', 0, '2026-01-01', NULL, NULL)"
                        ))
                        connection.execute(text(
                            "INSERT INTO category "
                            "(id, restaurant_id, name, sort_order, is_active) "
                            "VALUES (1, 1, 'Histórico', 0, 1)"
                        ))
                        connection.execute(text(
                            "INSERT INTO product "
                            "(id, restaurant_id, category_id, name, description, price_cents, "
                            "image_url, is_active, is_featured, available_from, available_until) "
                            "VALUES (1, 1, 1, 'Produto histórico', '', 1000, '', 1, 0, NULL, NULL)"
                        ))
                        connection.execute(text(
                            "INSERT INTO product_addon "
                            "(id, product_id, name, price_cents, is_active) "
                            "VALUES (1, 1, 'Adicional histórico', 250, 1)"
                        ))
                        connection.execute(text(
                            "INSERT INTO subscription "
                            "(id, restaurant_id, plan_id, amount_cents, provider_id, status, "
                            "checkout_url, external_reference, updated_at, created_at) "
                            "VALUES (1, 1, 1, 1990, NULL, 'authorized', NULL, "
                            "'migration-existing-subscription', '2026-01-01', '2026-01-01')"
                        ))
                        connection.execute(text(
                            'INSERT INTO "order" '
                            "(id, restaurant_id, customer_name, customer_phone, fulfillment, "
                            "address, payment_method, notes, items_json, subtotal_cents, "
                            "delivery_fee_cents, total_cents, discount_cents, created_at, "
                            "idempotency_key, status) VALUES "
                            "(1, 1, 'Cliente histórico', '11987654321', 'delivery', "
                            "'Rua histórica', 'Pix', '', '[]', 1000, 500, 1500, 0, "
                            "'2026-01-01', NULL, 'Concluído')"
                        ))
                        connection.execute(text(
                            "INSERT INTO payment "
                            "(id, provider_id, restaurant_id, subscription_id, amount_cents, "
                            "currency, status, approved_at, created_at) "
                            "VALUES (1, 'migration-existing-payment', 1, 1, 1990, "
                            "'BRL', 'approved', NULL, '2026-01-01')"
                        ))
                    order_id, subscription_id, payment_id = 1, 1, 1

                upgraded = runner.invoke(args=["db", "upgrade"])
                self.assertEqual(upgraded.exit_code, 0, f"{upgraded.output}\n{upgraded.exception!r}")
                with app.app_context():
                    self.assertEqual(
                        [(plan.slug, plan.price_cents) for plan in
                         Plan.query.order_by(Plan.price_cents).all()],
                        [("basic", 2000), ("professional", 3000), ("premium", 5000)],
                    )
                    subscription = db.session.get(Subscription, subscription_id)
                    self.assertEqual(subscription.amount_cents, 1990)
                    self.assertEqual(subscription.status, "authorized")
                    payment = db.session.get(Payment, payment_id)
                    self.assertEqual(payment.amount_cents, 1990)
                    self.assertEqual(payment.status, "approved")
                    order = db.session.get(Order, order_id)
                    self.assertEqual(order.customer_name, "Cliente histórico")
                    self.assertEqual(order.total_cents, 1500)
                    self.assertEqual(order.delivery_fee_status, "confirmed")
                    self.assertEqual(order.delivery_fee_cents, 500)
                    self.assertIsNone(order.delivery_city)
                    self.assertTrue(inspect(db.engine).has_table("delivery_rate"))
                    self.assertEqual(
                        db.session.get(ProductAddon, 1).price_cents, 250,
                    )
                    with db.engine.connect() as connection:
                        self.assertEqual(
                            connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one(),
                            1,
                        )
                    self.assertTrue(any(
                        foreign_key["name"] == "fk_product_category_tenant"
                        and foreign_key["constrained_columns"] == ["category_id", "restaurant_id"]
                        for foreign_key in inspect(db.engine).get_foreign_keys("product")
                    ))
                    self.assertTrue(any(
                        foreign_key["name"] == "fk_payment_subscription_tenant"
                        and foreign_key["constrained_columns"] == ["subscription_id", "restaurant_id"]
                        for foreign_key in inspect(db.engine).get_foreign_keys("payment")
                    ))

                downgraded = runner.invoke(args=["db", "downgrade", "e4b7c9d2a610"])
                self.assertEqual(downgraded.exit_code, 0, f"{downgraded.output}\n{downgraded.exception!r}")
                with app.app_context():
                    self.assertEqual(
                        db.session.execute(text(
                            "SELECT price_cents FROM plan WHERE slug='basic'"
                        )).scalar_one(),
                        1990,
                    )
                    self.assertEqual(
                        db.session.execute(text(
                            "SELECT amount_cents FROM subscription WHERE id=:id"
                        ), {"id": subscription_id}).scalar_one(),
                        1990,
                    )
                    self.assertEqual(
                        db.session.execute(text(
                            "SELECT amount_cents FROM payment WHERE id=:id"
                        ), {"id": payment_id}).scalar_one(),
                        1990,
                    )
                    self.assertFalse(inspect(db.engine).has_table("delivery_rate"))
                    self.assertNotIn(
                        "delivery_fee_status",
                        {column["name"] for column in inspect(db.engine).get_columns("order")},
                    )
            finally:
                with app.app_context():
                    db.session.remove()
                    db.engine.dispose()
