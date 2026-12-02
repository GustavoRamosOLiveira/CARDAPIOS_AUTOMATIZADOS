import hashlib
import hmac
import importlib.util
import io
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from unittest.mock import Mock, call, patch

from flask import request
import requests
from PIL import Image
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.schema import CreateIndex, CreateTable

from app import create_app
from app.extensions import db
from app.mercadopago_config import (
    MercadoPagoConfigurationError,
    resolve_mercadopago_credentials,
)
from app.models import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    AuditLog,
    Category,
    DeliveryRate,
    LoginRateLimit,
    Payment,
    Plan,
    Product,
    Order,
    Restaurant,
    Subscription,
    User,
    WebhookEvent,
)
from app.menu_import import MenuOcrUnavailableError, _read_ocr
from app.permissions import can_access_menu, is_trial_active
from app.restaurant import ORDER_STATUSES
from app.billing import valid_signature
from app.seed import seed_initial_data
from app.themes import THEMES, normalize_theme

_NO_PROVIDER_RESPONSE = object()
PONTODOSABOR_HTML = """<!doctype html>
<html><head><style>.card { color: red; }</style><link rel="stylesheet" href="menu.css"></head>
<body>
<script>const NOTE = "const DATA = [];";</script>
<script>
const DATA = [
  {name: 'Bebidas', items: [
    {c: 'REF-01', d: 'Suco de laranja', p: 22},
    {d: 'Refrigerante', p: {'300ml': 8.5, '500ml': 12.5}},
    {d: 'Água mineral', p: 'R$ 5,00'},
  ]},
  {name: 'Porções', items: [
    {d: 'Batata frita', p: [
      {name: 'Meia porção', price: 20},
      {name: 'Porção inteira', price: 35},
    ]},
  ]},
];
</script>
</body></html>"""


class VercelConfigurationTestCase(unittest.TestCase):
    def app_config(self, **overrides):
        config = {
            "TESTING": True,
            "SECRET_KEY": "vercel-config-test-secret-key-at-least-32",
            "VERCEL": True,
            "SQLALCHEMY_DATABASE_URI": "postgres://user:password@db.example.test:5432/cardapios",
            "APP_BASE_URL": "https://cardapios.example.test",
            "SESSION_COOKIE_SECURE": False,
        }
        config.update(overrides)
        return config

    def test_vercel_configuration_uses_postgresql_psycopg_and_secure_cookies(self):
        app = create_app(self.app_config())

        self.assertEqual(
            app.config["SQLALCHEMY_DATABASE_URI"],
            "postgresql+psycopg://user:password@db.example.test:5432/cardapios",
        )
        self.assertTrue(app.config["SESSION_COOKIE_SECURE"])
        self.assertEqual(app.config["PREFERRED_URL_SCHEME"], "https")
        self.assertEqual(app.config["MENU_IMPORT_MAX_UPLOAD_BYTES"], 4 * 1024 * 1024)
        self.assertEqual(app.config["SQLALCHEMY_ENGINE_OPTIONS"]["pool_size"], 1)

    def test_vercel_rejects_sqlite(self):
        with self.assertRaisesRegex(RuntimeError, "PostgreSQL"):
            create_app(self.app_config(SQLALCHEMY_DATABASE_URI="sqlite://"))

    def test_vercel_requires_https_app_base_url(self):
        with self.assertRaisesRegex(RuntimeError, "HTTPS"):
            create_app(self.app_config(APP_BASE_URL="http://cardapios.example.test"))


class OcrAdapterTestCase(unittest.TestCase):
    def test_configured_reader_is_used_without_tesseract(self):
        image = object()
        reader = Mock(return_value="Texto reconhecido")
        app = create_app({
            "TESTING": True,
            "SECRET_KEY": "ocr-adapter-test-secret-key-at-least-32",
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "MENU_OCR_READER": reader,
        })

        with app.app_context():
            self.assertEqual(_read_ocr(image), "Texto reconhecido")

        reader.assert_called_once_with(image)

    def test_configured_reader_must_return_text(self):
        app = create_app({
            "TESTING": True,
            "SECRET_KEY": "ocr-adapter-test-secret-key-at-least-32",
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "MENU_OCR_READER": Mock(return_value=None),
        })

        with app.app_context(), self.assertRaises(MenuOcrUnavailableError):
            _read_ocr(object())

    def test_vercel_does_not_assume_tesseract_is_installed(self):
        app = create_app({
            "TESTING": True,
            "SECRET_KEY": "vercel-ocr-test-secret-key-at-least-32",
            "VERCEL": True,
            "SQLALCHEMY_DATABASE_URI": "postgresql+psycopg://user:password@db.example.test/cardapios",
            "APP_BASE_URL": "https://cardapios.example.test",
        })

        with app.app_context(), patch(
            "app.menu_import.pytesseract.image_to_string",
        ) as tesseract:
            with self.assertRaisesRegex(MenuOcrUnavailableError, "Vercel"):
                _read_ocr(object())

        tesseract.assert_not_called()


class PlatformTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app({
            "TESTING": True,
            "SECRET_KEY": "test-key-not-for-production-123456789",
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "WTF_CSRF_ENABLED": False,
            "MERCADOPAGO_ENVIRONMENT": "sandbox",
            "MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "",
            "MERCADOPAGO_SANDBOX_WEBHOOK_SECRET": "webhook-test-secret",
            "MERCADOPAGO_PRODUCTION_ACCESS_TOKEN": "",
            "MERCADOPAGO_PRODUCTION_WEBHOOK_SECRET": "",
            "SQLALCHEMY_ENGINE_OPTIONS": {"connect_args": {"timeout": 30}},
        })
        self.context = self.app.app_context()
        self.context.push()
        db.drop_all()
        db.create_all()
        seed_initial_data(self.app)
        self.basic = Plan.query.filter_by(slug="basic").one()
        self.restaurant = Restaurant.query.filter_by(slug="restaurante-demo").one()
        self.restaurant.phone = "5511999999999"
        self.category = Category(restaurant_id=self.restaurant.id, name="Lanches")
        db.session.add(self.category)
        db.session.flush()
        self.product = Product(
            restaurant_id=self.restaurant.id, category_id=self.category.id,
            name="Hambúrguer", price_cents=2590,
        )
        db.session.add(self.product)
        self.admin = User(email="admin@example.test", password="Correct-Horse-Battery-1", role="superadmin")
        self.manager = User(
            email="manager@example.test", password="Correct-Horse-Battery-2",
            role="restaurant", restaurant_id=self.restaurant.id,
        )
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

    def create_partner(self, slug, plan, courtesy=False):
        if not self.client.get_cookie("session"):
            self.login("admin@example.test", "Correct-Horse-Battery-1")
        return self.client.post("/admin/restaurantes", data={
            "name": f"Restaurante {slug}",
            "slug": slug,
            "email": f"{slug}@example.test",
            "password": "Another-Strong-Password-3",
            "phone": "5511888888888",
            "plan": plan,
            "courtesy": "yes" if courtesy else "",
        })

    def menu_image_upload(self, filename):
        image_bytes = io.BytesIO()
        Image.new("RGB", (20, 20), "white").save(image_bytes, format="PNG")
        image_bytes.seek(0)
        return image_bytes, filename, "image/png"

    def menu_html_upload(self, content, filename="PONTODOSABOR.HTML"):
        html_bytes = io.BytesIO(content.encode("utf-8") if isinstance(content, str) else content)
        return html_bytes, filename, "text/html"

    def signed_webhook_headers(self, timestamp, request_id, resource_id):
        manifest = f"id:{resource_id.lower()};request-id:{request_id};ts:{timestamp};"
        signature = hmac.new(
            b"webhook-test-secret", manifest.encode(), hashlib.sha256,
        ).hexdigest()
        return {
            "x-signature": f"ts={timestamp},v1={signature}",
            "x-request-id": request_id,
        }

    def create_authorized_basic_subscription(self):
        self.restaurant.access_override = None
        self.restaurant.plan_id = self.basic.id
        subscription = Subscription(
            restaurant_id=self.restaurant.id,
            plan_id=self.basic.id,
            amount_cents=1990,
            provider_id="preapproval-webhook",
            status="authorized",
            external_reference="external-webhook-reference",
        )
        db.session.add(subscription)
        db.session.commit()
        return subscription

    def test_seed_has_exact_plans_and_courtesy_partner(self):
        self.assertEqual(
            [(plan.slug, plan.price_cents) for plan in Plan.query.order_by(Plan.price_cents).all()],
            [("basic", 2000), ("professional", 3000), ("premium", 5000)],
        )
        self.assertTrue(self.restaurant.courtesy)
        self.assertEqual(self.restaurant.access_override, "free")
        self.assertEqual(self.restaurant.plan.slug, "premium")
        self.assertTrue(can_access_menu(self.restaurant))

    def test_login_rate_limit_hashes_client_ip_and_blocks_repeated_failures(self):
        remote_addr = "192.0.2.10"
        client = self.app.test_client()
        for attempt in range(10):
            response = client.post(
                "/entrar",
                data={"email": "manager@example.test", "password": "wrong"},
                environ_base={"REMOTE_ADDR": remote_addr},
            )
            self.assertEqual(response.status_code, 429 if attempt == 9 else 200)

        bucket = LoginRateLimit.query.one()
        self.assertEqual(len(bucket.ip_hash), 64)
        self.assertNotEqual(bucket.ip_hash, remote_addr)
        blocked = client.post(
            "/entrar",
            data={"email": "manager@example.test", "password": "Correct-Horse-Battery-2"},
            environ_base={"REMOTE_ADDR": remote_addr},
        )
        self.assertEqual(blocked.status_code, 429)

        other_client = self.app.test_client()
        allowed = other_client.post(
            "/entrar",
            data={"email": "manager@example.test", "password": "Correct-Horse-Battery-2"},
            environ_base={"REMOTE_ADDR": "192.0.2.11"},
        )
        self.assertEqual(allowed.status_code, 302)

    def test_health_endpoint_reports_database_status_without_details(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"status": "ok", "database": "ok"})
        self.assertIn("X-Request-ID", response.headers)
        self.assertEqual(response.headers["Cache-Control"], "no-store")

        with patch(
            "app.menu.db.session.execute",
            side_effect=OperationalError("SELECT 1", {}, Exception("sensitive connection detail")),
        ):
            unhealthy = self.client.get("/health")
        self.assertEqual(unhealthy.status_code, 503)
        self.assertEqual(
            unhealthy.get_json(),
            {"status": "unhealthy", "database": "unavailable"},
        )
        self.assertNotIn(b"sensitive connection detail", unhealthy.data)

    def test_sandbox_credentials_require_explicit_sandbox_pair(self):
        config = {
            "MERCADOPAGO_ENVIRONMENT": "sandbox",
            "MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token",
            "MERCADOPAGO_SANDBOX_WEBHOOK_SECRET": "test-webhook-secret",
        }
        self.assertEqual(
            resolve_mercadopago_credentials(config),
            ("APP_USR-test-token", "test-webhook-secret"),
        )

    def test_production_credentials_require_explicit_production_pair(self):
        config = {
            "MERCADOPAGO_ENVIRONMENT": "production",
            "MERCADOPAGO_PRODUCTION_ACCESS_TOKEN": "APP_USR-production-token",
            "MERCADOPAGO_PRODUCTION_WEBHOOK_SECRET": "production-webhook-secret",
        }
        self.assertEqual(
            resolve_mercadopago_credentials(config),
            ("APP_USR-production-token", "production-webhook-secret"),
        )

    def test_missing_or_invalid_mercado_pago_environment_is_rejected(self):
        for config in (
            {},
            {"MERCADOPAGO_ENVIRONMENT": ""},
            {"MERCADOPAGO_ENVIRONMENT": "prod"},
        ):
            with self.subTest(config=config):
                with self.assertRaises(MercadoPagoConfigurationError):
                    resolve_mercadopago_credentials(config)

    def test_selected_environment_uses_its_credentials_when_both_pairs_are_configured(self):
        config = {
            "MERCADOPAGO_ENVIRONMENT": "sandbox",
            "MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token",
            "MERCADOPAGO_SANDBOX_WEBHOOK_SECRET": "test-webhook-secret",
            "MERCADOPAGO_PRODUCTION_ACCESS_TOKEN": "APP_USR-production-token",
            "MERCADOPAGO_PRODUCTION_WEBHOOK_SECRET": "production-webhook-secret",
        }
        self.assertEqual(
            resolve_mercadopago_credentials(config),
            ("APP_USR-test-token", "test-webhook-secret"),
        )
        config["MERCADOPAGO_ENVIRONMENT"] = "production"
        self.assertEqual(
            resolve_mercadopago_credentials(config),
            ("APP_USR-production-token", "production-webhook-secret"),
        )

    def test_legacy_or_mixed_environment_credentials_are_rejected(self):
        with self.assertRaises(MercadoPagoConfigurationError):
            resolve_mercadopago_credentials({
                "MERCADOPAGO_ENVIRONMENT": "sandbox",
                "MERCADOPAGO_ACCESS_TOKEN": "legacy-token",
            })

    def test_selected_environment_requires_both_nonempty_string_credentials(self):
        for config in (
            {
                "MERCADOPAGO_ENVIRONMENT": "sandbox",
                "MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "test-token",
            },
            {
                "MERCADOPAGO_ENVIRONMENT": "sandbox",
                "MERCADOPAGO_SANDBOX_ACCESS_TOKEN": None,
                "MERCADOPAGO_SANDBOX_WEBHOOK_SECRET": "test-secret",
            },
            {
                "MERCADOPAGO_ENVIRONMENT": "sandbox",
                "MERCADOPAGO_SANDBOX_ACCESS_TOKEN": " ",
                "MERCADOPAGO_SANDBOX_WEBHOOK_SECRET": "test-secret",
            },
        ):
            with self.subTest(config=config):
                with self.assertRaises(MercadoPagoConfigurationError):
                    resolve_mercadopago_credentials(config)

    def test_partial_unique_subscription_index_compiles_for_sqlite_and_postgresql(self):
        index = next(
            index for index in Subscription.__table__.indexes
            if index.name == "uq_subscription_open_per_restaurant"
        )
        sqlite_ddl = str(CreateIndex(index).compile(dialect=sqlite.dialect()))
        postgres_ddl = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
        for ddl in (sqlite_ddl, postgres_ddl):
            self.assertIn("CREATE UNIQUE INDEX", ddl)
            self.assertIn("WHERE status IN ('pending', 'authorized', 'paused')", ddl)

    def test_tenant_composite_constraints_compile_for_sqlite_and_postgresql(self):
        for dialect in (sqlite.dialect(), postgresql.dialect()):
            product_ddl = str(CreateTable(Product.__table__).compile(dialect=dialect))
            payment_ddl = str(CreateTable(Payment.__table__).compile(dialect=dialect))
            self.assertIn("fk_product_category_tenant", product_ddl)
            self.assertIn("FOREIGN KEY(category_id, restaurant_id)", product_ddl)
            self.assertIn("fk_payment_subscription_tenant", payment_ddl)
            self.assertIn("FOREIGN KEY(subscription_id, restaurant_id)", payment_ddl)

    def test_official_prices_are_fixed_in_code_and_displayed_consistently(self):
        official_prices = {"basic": 2000, "professional": 3000, "premium": 5000}
        for slug, price_cents in official_prices.items():
            plan = Plan.query.filter_by(slug=slug).one()
            plan.price_cents = 1
            self.assertEqual(plan.official_price_cents, price_cents)
        db.session.commit()

        home_page = self.client.get("/")
        self.assertEqual(home_page.status_code, 200)
        for price in ("R$ 20,00", "R$ 30,00", "R$ 50,00"):
            self.assertIn(price.encode(), home_page.data)

        self.login("manager@example.test", "Correct-Horse-Battery-2")
        billing_page = self.client.get("/cobranca/")
        self.assertEqual(billing_page.status_code, 200)
        for price in ("R$ 20,00", "R$ 30,00", "R$ 50,00"):
            self.assertIn(price.encode(), billing_page.data)

        self.client.post("/sair")
        self.login("admin@example.test", "Correct-Horse-Battery-1")
        admin_page = self.client.get("/admin/")
        self.assertEqual(admin_page.status_code, 200)
        for price in ("R$ 20,00", "R$ 30,00", "R$ 50,00"):
            self.assertIn(price.encode(), admin_page.data)
        self.assertNotIn(b'name="price"', admin_page.data)

    def test_unmapped_plan_price_does_not_break_pages_or_allow_checkout(self):
        custom = Plan(
            slug="custom", name="Plano legado", price_cents=1234,
            product_limit=None, category_limit=None, features_json="{}",
        )
        db.session.add(custom)
        db.session.commit()
        self.assertIsNone(custom.official_price_cents)

        home_page = self.client.get("/")
        self.assertEqual(home_page.status_code, 200)
        self.assertIn(b"Plano legado", home_page.data)
        self.assertIn(b"Pre\xc3\xa7o n\xc3\xa3o configurado", home_page.data)

        self.login("manager@example.test", "Correct-Horse-Battery-2")
        billing_page = self.client.get("/cobranca/")
        self.assertEqual(billing_page.status_code, 200)
        self.assertIn(b"Plano legado", billing_page.data)
        self.assertNotIn(b"Assinar Plano legado", billing_page.data)
        with patch.dict(self.app.config, {
            "MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token",
        }):
            with patch("app.billing.requests.post") as create_preapproval:
                response = self.client.post("/cobranca/checkout", data={"plan": "custom"})
        self.assertEqual(response.status_code, 400)
        create_preapproval.assert_not_called()
        self.assertEqual(Subscription.query.count(), 0)

        self.client.post("/sair")
        self.login("admin@example.test", "Correct-Horse-Battery-1")
        admin_page = self.client.get("/admin/")
        self.assertEqual(admin_page.status_code, 200)
        self.assertIn(b"Plano legado", admin_page.data)
        self.assertIn(b"N\xc3\xa3o configurado", admin_page.data)

    def test_manipulated_admin_request_cannot_change_plan_price_or_other_records(self):
        self.login("admin@example.test", "Correct-Horse-Battery-1")
        plan = Plan.query.filter_by(slug="basic").one()
        original_price = plan.price_cents
        counts = {
            model.__name__: model.query.count()
            for model in (Restaurant, User, Product, Order, Payment, Subscription)
        }
        response = self.client.post(f"/admin/planos/{plan.id}", data={
            "price": "0.01",
            "product_limit": "999",
            "category_limit": "999",
        })
        self.assertEqual(response.status_code, 400)
        db.session.refresh(plan)
        self.assertEqual(plan.price_cents, original_price)
        self.assertEqual(
            {
                model.__name__: model.query.count()
                for model in (Restaurant, User, Product, Order, Payment, Subscription)
            },
            counts,
        )
        self.assertTrue(self.restaurant.courtesy)
        self.assertIsNone(self.restaurant.trial_started_at)
        self.assertIsNone(self.restaurant.trial_ends_at)

    def test_checkout_sends_official_price_to_mercado_pago(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        premium = Plan.query.filter_by(slug="premium").one()
        premium.price_cents = 1
        db.session.commit()
        provider_response = Mock()
        provider_response.json.return_value = {
            "id": "preapproval-official-price",
            "init_point": "https://www.mercadopago.com.br/subscriptions/checkout",
        }
        with patch.dict(self.app.config, {
            "MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token",
            "MERCADOPAGO_PRODUCTION_ACCESS_TOKEN": "APP_USR-production-token",
            "MERCADOPAGO_PRODUCTION_WEBHOOK_SECRET": "production-webhook-secret",
        }):
            with patch("app.billing.requests.post", return_value=provider_response) as create_preapproval:
                response = self.client.post("/cobranca/checkout", data={"plan": "premium"})

        self.assertEqual(response.status_code, 303)
        payload = create_preapproval.call_args.kwargs["json"]
        self.assertEqual(payload["auto_recurring"]["transaction_amount"], 50.0)
        self.assertEqual(
            create_preapproval.call_args.kwargs["headers"]["Authorization"],
            "Bearer APP_USR-test-token",
        )
        subscription = Subscription.query.filter_by(provider_id="preapproval-official-price").one()
        self.assertEqual(subscription.amount_cents, 5000)

    def test_invalid_provider_checkout_url_is_not_saved_or_redirected(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        provider_response = Mock()
        provider_response.json.return_value = {
            "id": "preapproval-invalid-url",
            "init_point": "https://attacker.example/checkout",
        }
        with patch.dict(self.app.config, {"MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token"}):
            with patch("app.billing.requests.post", return_value=provider_response) as create_preapproval:
                first_response = self.client.post("/cobranca/checkout", data={"plan": "basic"})
                second_response = self.client.post("/cobranca/checkout", data={"plan": "basic"})

        self.assertEqual(first_response.status_code, 502)
        self.assertEqual(second_response.status_code, 502)
        self.assertNotIn("Location", first_response.headers)
        self.assertNotIn("Location", second_response.headers)
        create_preapproval.assert_called_once()
        subscription = Subscription.query.filter_by(
            provider_id="preapproval-invalid-url",
        ).one()
        self.assertIsNone(subscription.checkout_url)

    def test_checkout_preserves_existing_subscription_amount(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        professional = Plan.query.filter_by(slug="professional").one()
        subscription = Subscription(
            restaurant_id=self.restaurant.id,
            plan_id=professional.id,
            amount_cents=1234,
            status="pending",
            external_reference="existing-pending-subscription",
        )
        db.session.add(subscription)
        db.session.commit()
        provider_response = Mock()
        provider_response.json.return_value = {
            "id": "preapproval-existing-amount",
            "init_point": "https://www.mercadopago.com.br/subscriptions/checkout",
        }
        with patch.dict(self.app.config, {"MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token"}):
            with patch("app.billing.requests.post", return_value=provider_response) as create_preapproval:
                response = self.client.post("/cobranca/checkout", data={"plan": "professional"})

        self.assertEqual(response.status_code, 303)
        payload = create_preapproval.call_args.kwargs["json"]
        self.assertEqual(payload["auto_recurring"]["transaction_amount"], 12.34)
        db.session.refresh(subscription)
        self.assertEqual(subscription.amount_cents, 1234)

    def test_pending_checkout_is_reused_without_creating_another_preapproval(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        professional = Plan.query.filter_by(slug="professional").one()
        subscription = Subscription(
            restaurant_id=self.restaurant.id,
            plan_id=professional.id,
            amount_cents=3900,
            provider_id="existing-preapproval",
            status="pending",
            checkout_url="https://www.mercadopago.com.br/subscriptions/existing",
            external_reference="existing-pending-checkout",
        )
        db.session.add(subscription)
        db.session.commit()

        with patch.dict(self.app.config, {"MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token"}):
            with patch("app.billing.requests.post") as create_preapproval:
                response = self.client.post("/cobranca/checkout", data={"plan": "professional"})

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], subscription.checkout_url)
        create_preapproval.assert_not_called()
        self.assertEqual(Subscription.query.filter_by(restaurant_id=self.restaurant.id).count(), 1)

    def test_authorized_subscription_blocks_duplicate_and_plan_switch(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        professional = Plan.query.filter_by(slug="professional").one()
        subscription = Subscription(
            restaurant_id=self.restaurant.id,
            plan_id=professional.id,
            amount_cents=3900,
            provider_id="authorized-preapproval",
            status="authorized",
            external_reference="authorized-subscription",
        )
        db.session.add(subscription)
        db.session.commit()

        with patch.dict(self.app.config, {"MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token"}):
            with patch("app.billing.requests.post") as create_preapproval:
                same_plan = self.client.post("/cobranca/checkout", data={"plan": "professional"})
                other_plan = self.client.post("/cobranca/checkout", data={"plan": "premium"})

        self.assertEqual(same_plan.status_code, 409)
        self.assertEqual(other_plan.status_code, 409)
        create_preapproval.assert_not_called()
        db.session.refresh(subscription)
        self.assertEqual(subscription.status, "authorized")
        self.assertEqual(subscription.amount_cents, 3900)
        self.assertEqual(Subscription.query.filter_by(restaurant_id=self.restaurant.id).count(), 1)

    def test_different_restaurants_can_create_independent_subscriptions(self):
        self.create_partner("second-billing-restaurant", "basic")
        self.client.post("/sair")
        self.login("manager@example.test", "Correct-Horse-Battery-2")

        created_preapproval_ids = iter(("provider-1", "provider-2"))

        def create_preapproval(*args, **kwargs):
            response = Mock()
            response.raise_for_status.return_value = None
            response.json.return_value = {
                "id": next(created_preapproval_ids),
                "init_point": "https://www.mercadopago.com.br/subscriptions/checkout",
            }
            return response

        with patch.dict(self.app.config, {"MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token"}):
            with patch("app.billing.requests.post", side_effect=create_preapproval) as provider:
                first_response = self.client.post(
                    "/cobranca/checkout", data={"plan": "professional"},
                )
                self.client.post("/sair")
                self.login("second-billing-restaurant@example.test", "Another-Strong-Password-3")
                second_response = self.client.post(
                    "/cobranca/checkout", data={"plan": "professional"},
                )

        self.assertEqual([first_response.status_code, second_response.status_code], [303, 303])
        self.assertEqual(provider.call_count, 2)
        subscriptions = Subscription.query.order_by(Subscription.restaurant_id).all()
        self.assertEqual(len(subscriptions), 2)
        self.assertEqual(len({subscription.restaurant_id for subscription in subscriptions}), 2)

    def test_simultaneous_checkouts_create_one_subscription_and_share_idempotency_key(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = (Path(temp_dir) / "concurrent-checkout.db").as_posix()
            app = create_app({
                "TESTING": True,
                "SECRET_KEY": "concurrency-test-secret-key-at-least-32",
                "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path}",
                "WTF_CSRF_ENABLED": False,
                "MERCADOPAGO_ENVIRONMENT": "sandbox",
                "MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token",
                "MERCADOPAGO_SANDBOX_WEBHOOK_SECRET": "webhook-test-secret",
                "MERCADOPAGO_PRODUCTION_ACCESS_TOKEN": "",
                "MERCADOPAGO_PRODUCTION_WEBHOOK_SECRET": "",
            })
            with app.app_context():
                db.create_all()
                seed_initial_data(app)
                plan = Plan.query.filter_by(slug="professional").one()
                restaurant = Restaurant(
                    name="Concorrência",
                    slug="concorrencia",
                    plan_id=plan.id,
                    phone="5511888888888",
                )
                db.session.add(restaurant)
                db.session.flush()
                restaurant_id = restaurant.id
                db.session.add(User(
                    email="concurrent-manager@example.test",
                    password="Another-Strong-Password-3",
                    role="restaurant",
                    restaurant_id=restaurant.id,
                ))
                db.session.commit()

            barrier = threading.Barrier(2)

            def wait_before_insert(mapper, connection, target):
                if target.restaurant_id == restaurant_id:
                    barrier.wait(timeout=15)

            event.listen(Subscription, "before_insert", wait_before_insert)
            try:
                clients = []
                for _ in range(2):
                    client = app.test_client()
                    login = client.post("/entrar", data={
                        "email": "concurrent-manager@example.test",
                        "password": "Another-Strong-Password-3",
                    })
                    self.assertEqual(login.status_code, 302)
                    clients.append(client)

                def provider_response(*args, **kwargs):
                    response = Mock()
                    response.raise_for_status.return_value = None
                    response.json.return_value = {
                        "id": "concurrent-preapproval",
                        "init_point": "https://www.mercadopago.com.br/subscriptions/checkout",
                    }
                    return response

                with patch("app.billing.requests.post", side_effect=provider_response) as provider:
                    with ThreadPoolExecutor(max_workers=2) as executor:
                        responses = list(executor.map(
                            lambda client: client.post(
                                "/cobranca/checkout",
                                data={"plan": "professional"},
                            ),
                            clients,
                        ))
                self.assertTrue(all(response.status_code == 303 for response in responses))
                self.assertGreaterEqual(provider.call_count, 1)
                idempotency_keys = {
                    call.kwargs["headers"]["X-Idempotency-Key"]
                    for call in provider.call_args_list
                }
                self.assertEqual(len(idempotency_keys), 1)
                with app.app_context():
                    subscriptions = Subscription.query.filter_by(
                        restaurant_id=restaurant_id,
                    ).all()
                    self.assertEqual(len(subscriptions), 1)
            finally:
                event.remove(Subscription, "before_insert", wait_before_insert)
                with app.app_context():
                    db.session.remove()
                    db.engine.dispose()

    def test_plan_price_sync_changes_only_plan_rows(self):
        basic = Plan.query.filter_by(slug="basic").one()
        basic.price_cents = 1
        subscription = Subscription(
            restaurant_id=self.restaurant.id,
            plan_id=basic.id,
            amount_cents=1777,
            provider_id="existing-provider-subscription",
            status="authorized",
            external_reference="existing-provider-reference",
        )
        db.session.add(subscription)
        db.session.flush()
        payment = Payment(
            provider_id="existing-provider-payment",
            restaurant_id=self.restaurant.id,
            subscription_id=subscription.id,
            amount_cents=1777,
            status="approved",
        )
        db.session.add(payment)
        db.session.commit()

        result = self.app.test_cli_runner().invoke(args=["sync-plan-prices"])
        self.assertEqual(result.exit_code, 0, result.output or repr(result.exception))
        db.session.refresh(basic)
        db.session.refresh(subscription)
        db.session.refresh(payment)
        self.assertEqual(basic.price_cents, 2000)
        self.assertEqual(subscription.amount_cents, 1777)
        self.assertEqual(subscription.status, "authorized")
        self.assertEqual(payment.amount_cents, 1777)
        self.assertEqual(payment.status, "approved")

    def test_new_premium_partner_gets_exactly_two_days_of_trial_and_premium_features(self):
        self.create_partner("trial-premium", "premium")
        partner = Restaurant.query.filter_by(slug="trial-premium").one()
        self.assertEqual(partner.trial_ends_at - partner.trial_started_at, timedelta(days=2))
        self.assertTrue(can_access_menu(partner))
        self.assertTrue(is_trial_active(partner, now=partner.trial_ends_at - timedelta(microseconds=1)))
        self.assertFalse(is_trial_active(partner, now=partner.trial_ends_at))
        self.assertTrue(partner.plan.features["advanced_customization"])
        admin_page = self.client.get("/admin/")
        self.assertIn("teste Premium até".encode(), admin_page.data)
        self.client.post("/sair")
        self.login("trial-premium@example.test", "Another-Strong-Password-3")
        restaurant_page = self.client.get("/painel/")
        self.assertIn("Teste gratuito Premium ativo até".encode(), restaurant_page.data)

    def test_premium_trial_grants_access_before_expiry(self):
        self.create_partner("trial-current", "premium")
        partner = Restaurant.query.filter_by(slug="trial-current").one()
        self.assertTrue(can_access_menu(partner))

    def test_expired_premium_trial_without_payment_blocks_public_menu(self):
        self.create_partner("trial-expired", "premium")
        partner = Restaurant.query.filter_by(slug="trial-expired").one()
        partner.trial_started_at = datetime.now(timezone.utc) - timedelta(days=3)
        partner.trial_ends_at = datetime.now(timezone.utc) - timedelta(days=1)
        db.session.commit()
        self.assertFalse(can_access_menu(partner))
        self.assertEqual(self.client.get("/trial-expired").status_code, 404)

    def test_expired_premium_trial_keeps_access_with_authorized_subscription_and_approved_payment(self):
        self.create_partner("trial-paid", "premium")
        partner = Restaurant.query.filter_by(slug="trial-paid").one()
        partner.trial_started_at = datetime.now(timezone.utc) - timedelta(days=3)
        partner.trial_ends_at = datetime.now(timezone.utc) - timedelta(days=1)
        subscription = Subscription(
            restaurant_id=partner.id, plan_id=partner.plan_id, amount_cents=4900,
            status="authorized", external_reference="trial-paid-subscription",
        )
        db.session.add(subscription)
        db.session.flush()
        db.session.add(Payment(
            provider_id="trial-paid-payment", restaurant_id=partner.id,
            subscription_id=subscription.id, amount_cents=4900, currency="BRL",
            status="approved", approved_at=datetime.now(timezone.utc),
        ))
        db.session.commit()
        self.assertTrue(can_access_menu(partner))

    def test_basic_and_professional_new_partners_do_not_receive_trials(self):
        for slug, plan in (("trial-basic", "basic"), ("trial-pro", "professional")):
            self.create_partner(slug, plan)
            partner = Restaurant.query.filter_by(slug=slug).one()
            self.assertIsNone(partner.trial_started_at)
            self.assertIsNone(partner.trial_ends_at)
            self.assertFalse(can_access_menu(partner))

    def test_demo_restaurant_courtesy_has_no_trial_and_remains_accessible(self):
        self.assertTrue(self.restaurant.courtesy)
        self.assertIsNone(self.restaurant.trial_started_at)
        self.assertIsNone(self.restaurant.trial_ends_at)
        self.assertTrue(can_access_menu(self.restaurant))

    def test_manual_block_takes_precedence_over_active_premium_trial(self):
        self.create_partner("trial-blocked", "premium")
        partner = Restaurant.query.filter_by(slug="trial-blocked").one()
        partner.access_override = "blocked"
        db.session.commit()
        self.assertFalse(can_access_menu(partner))

    def test_plan_changes_do_not_restart_or_grant_a_trial(self):
        self.create_partner("trial-no-reset", "premium")
        partner = Restaurant.query.filter_by(slug="trial-no-reset").one()
        original_start, original_end = partner.trial_started_at, partner.trial_ends_at
        for plan in ("basic", "premium"):
            self.client.post(f"/admin/restaurantes/{partner.id}", data={
                "name": partner.name, "slug": partner.slug, "phone": partner.phone,
                "plan": plan, "access_override": "", "is_active": "yes",
            })
            db.session.refresh(partner)
            self.assertEqual(partner.trial_started_at, original_start)
            self.assertEqual(partner.trial_ends_at, original_end)

    def test_trial_access_is_isolated_between_restaurants(self):
        self.create_partner("trial-tenant-a", "premium")
        self.create_partner("trial-tenant-b", "premium")
        first = Restaurant.query.filter_by(slug="trial-tenant-a").one()
        second = Restaurant.query.filter_by(slug="trial-tenant-b").one()
        second.trial_started_at = datetime.now(timezone.utc) - timedelta(days=3)
        second.trial_ends_at = datetime.now(timezone.utc) - timedelta(days=1)
        first_sub = Subscription(
            restaurant_id=first.id, plan_id=first.plan_id, amount_cents=4900,
            status="authorized", external_reference="tenant-a-subscription",
        )
        second_sub = Subscription(
            restaurant_id=second.id, plan_id=second.plan_id, amount_cents=4900,
            status="authorized", external_reference="tenant-b-subscription",
        )
        db.session.add_all([first_sub, second_sub])
        db.session.flush()
        db.session.add(Payment(
            provider_id="tenant-a-payment", restaurant_id=first.id,
            subscription_id=first_sub.id, amount_cents=4900, currency="BRL",
            status="approved", approved_at=datetime.now(timezone.utc),
        ))
        db.session.commit()
        self.assertTrue(can_access_menu(first))
        self.assertFalse(can_access_menu(second))

    def test_manual_admin_override_precedes_payment_state(self):
        self.restaurant.access_override = "blocked"
        db.session.commit()
        self.assertFalse(can_access_menu(self.restaurant))
        self.restaurant.access_override = "free"
        self.restaurant.is_active = True
        db.session.commit()
        self.assertTrue(can_access_menu(self.restaurant))

    def test_menu_requires_confirmed_subscription_payment_in_automatic_mode(self):
        self.restaurant.access_override = None
        self.restaurant.plan_id = self.basic.id
        subscription = Subscription(
            restaurant_id=self.restaurant.id, plan_id=self.basic.id,
            amount_cents=1990, status="authorized", external_reference="external-ref-1",
        )
        db.session.add(subscription)
        db.session.commit()
        self.assertFalse(can_access_menu(self.restaurant))
        db.session.add(Payment(
            provider_id="payment-1", restaurant_id=self.restaurant.id,
            subscription_id=subscription.id, amount_cents=1990, status="approved",
            approved_at=datetime.now(timezone.utc),
        ))
        db.session.commit()
        self.assertTrue(can_access_menu(self.restaurant))
        payment = Payment.query.filter_by(provider_id="payment-1").one()
        payment.approved_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        db.session.commit()
        self.assertFalse(can_access_menu(self.restaurant))

    def test_order_uses_server_price_and_records_order(self):
        payload = {
            "idempotency_key": "5968f602-342c-41e4-90ea-4246cdb5a811",
            "customer_name": "Cliente",
            "customer_phone": "11987654321",
            "fulfillment": "delivery",
            "address": "Rua Um, 10",
            "payment_method": "Pix",
            "items": [{"product_id": self.product.id, "quantity": 2, "unit_price": 1}],
        }
        response = self.client.post(f"/api/restaurantes/{self.restaurant.slug}/pedidos", json=payload)
        self.assertEqual(response.status_code, 200)
        order = self.restaurant.orders[0]
        self.assertEqual(order.total_cents, 5180)
        self.assertEqual(order.status, "Aguardando confirmação")
        self.assertEqual(order.customer_name, "Cliente")
        self.assertEqual(order.customer_phone, "11987654321")
        whatsapp_url = response.get_json()["whatsapp_url"]
        self.assertIn("wa.me/5511999999999", whatsapp_url)
        message = parse_qs(urlparse(whatsapp_url).query)["text"][0]
        self.assertIn(f"#{order.id}", message)
        self.assertIn("Cliente: Cliente", message)
        self.assertIn(f"2x {self.product.name}", message)
        self.assertIn("R$ 25,90", message)
        self.assertIn("Total: R$ 51,80", message)
        duplicate = self.client.post(f"/api/restaurantes/{self.restaurant.slug}/pedidos", json=payload)
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(duplicate.get_json()["order_id"], order.id)
        self.assertEqual(Order.query.count(), 1)

    def test_restaurant_dashboard_shows_and_updates_its_orders(self):
        order = Order(
            restaurant_id=self.restaurant.id, idempotency_key="8758c9f0-d3e2-4e8b-9985-c51dd664a10e",
            customer_name="Cliente Painel", customer_phone="11987654321", fulfillment="pickup",
            payment_method="Pix", items_json=json.dumps([{"product": self.product.name, "quantity": 1,
                "unit_price_cents": self.product.price_cents, "addons": [], "note": ""}], ensure_ascii=False),
            subtotal_cents=2590, total_cents=2590,
        )
        db.session.add(order)
        db.session.commit()
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post(f"/painel/pedidos/{order.id}/status", data={"status": ORDER_STATUSES[1]})
        self.assertEqual(response.status_code, 302)
        page = self.client.get("/painel/")
        active_section = page.data.split(b'<section class="panel" id="pedidos">', 1)[1].split(b"</section>", 1)[0]
        self.assertIn(f"#{order.id}".encode(), active_section)

        self.client.post(f"/painel/pedidos/{order.id}/status", data={"status": ORDER_STATUSES[2]})
        page = self.client.get("/painel/")
        active_section = page.data.split(b'<section class="panel" id="pedidos">', 1)[1].split(b"</section>", 1)[0]
        self.assertIn(f"#{order.id}".encode(), active_section)

        self.client.post(f"/painel/pedidos/{order.id}/status", data={"status": ORDER_STATUSES[4]})
        db.session.refresh(order)
        self.assertEqual(order.status, ORDER_STATUSES[4])
        page = self.client.get("/painel/")
        active_section = page.data.split(b'<section class="panel" id="pedidos">', 1)[1].split(b"</section>", 1)[0]
        history_section = page.data.split(b'<section class="panel" id="historico-pedidos">', 1)[1].split(b"</section>", 1)[0]
        self.assertNotIn(f"#{order.id}".encode(), active_section)
        self.assertIn(f"#{order.id}".encode(), history_section)
        self.assertIn(b"Cliente Painel", history_section)
        self.assertIn(self.product.name.encode(), history_section)

    def test_restaurant_cannot_view_or_update_another_restaurants_order(self):
        other = Restaurant(name="Outro", slug="outro", plan_id=self.basic.id, access_override="free")
        db.session.add(other)
        db.session.flush()
        order = Order(
            restaurant_id=other.id, customer_name="Cliente Privado do Outro", customer_phone="11987654321",
            fulfillment="pickup", payment_method="Pix", items_json="[]", subtotal_cents=0, total_cents=0,
            status=ORDER_STATUSES[4],
        )
        db.session.add(order)
        db.session.commit()
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        page = self.client.get("/painel/")
        history_section = page.data.split(b'<section class="panel" id="historico-pedidos">', 1)[1].split(b"</section>", 1)[0]
        self.assertNotIn(b"Cliente Privado do Outro", history_section)
        response = self.client.post(f"/painel/pedidos/{order.id}/status", data={"status": ORDER_STATUSES[4]})
        self.assertEqual(response.status_code, 404)

    def test_quote_returns_server_calculated_total(self):
        response = self.client.post(f"/api/restaurantes/{self.restaurant.slug}/cotacao", json={
            "fulfillment": "delivery",
            "items": [{"product_id": self.product.id, "quantity": 2, "unit_price": 1}],
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["total_cents"], 5180)

    def test_basic_plan_delivery_fee_is_pending_and_pickup_is_unavailable(self):
        self.restaurant.plan_id = self.basic.id
        db.session.commit()
        quote_url = f"/api/restaurantes/{self.restaurant.slug}/cotacao"
        delivery_quote = self.client.post(quote_url, json={
            "fulfillment": "delivery",
            "items": [{"product_id": self.product.id, "quantity": 1}],
        })
        self.assertEqual(delivery_quote.status_code, 200)
        self.assertIsNone(delivery_quote.get_json()["total_cents"])
        self.assertEqual(delivery_quote.get_json()["partial_total_cents"], 2590)
        self.assertTrue(delivery_quote.get_json()["delivery_fee_pending"])

        pickup_quote = self.client.post(quote_url, json={
            "fulfillment": "pickup",
            "items": [{"product_id": self.product.id, "quantity": 1}],
        })
        self.assertEqual(pickup_quote.status_code, 403)

        order = self.client.post(
            f"/api/restaurantes/{self.restaurant.slug}/pedidos",
            json={
                "idempotency_key": "2968f602-342c-41e4-90ea-4246cdb5a812",
                "customer_name": "Cliente",
                "customer_phone": "11987654321",
                "fulfillment": "delivery",
                "address": "Rua Um, 10",
                "payment_method": "Pix",
                "items": [{"product_id": self.product.id, "quantity": 1}],
            },
        )
        self.assertEqual(order.status_code, 200)
        self.assertTrue(order.get_json()["delivery_fee_pending"])
        self.assertEqual(Order.query.one().delivery_fee_status, "pending")

    def test_order_quote_and_creation_reject_total_above_integer_limit(self):
        self.product.price_cents = 2_147_483_647
        self.restaurant.delivery_fee_cents = 1
        db.session.commit()
        quote = self.client.post(f"/api/restaurantes/{self.restaurant.slug}/cotacao", json={
            "fulfillment": "delivery",
            "items": [{"product_id": self.product.id, "quantity": 1}],
        })
        self.assertEqual(quote.status_code, 400)
        self.assertIn("limite permitido", quote.get_json()["error"])

        order = self.client.post(f"/api/restaurantes/{self.restaurant.slug}/pedidos", json={
            "idempotency_key": "1968f602-342c-41e4-90ea-4246cdb5a812",
            "customer_name": "Cliente",
            "customer_phone": "11987654321",
            "fulfillment": "delivery",
            "address": "Rua Um, 10",
            "payment_method": "Pix",
            "items": [{"product_id": self.product.id, "quantity": 1}],
        })
        self.assertEqual(order.status_code, 400)
        self.assertEqual(Order.query.count(), 0)

    def test_delivery_fee_confirmation_rejects_total_above_integer_limit(self):
        order = Order(
            restaurant_id=self.restaurant.id,
            customer_name="Cliente",
            customer_phone="11987654321",
            fulfillment="delivery",
            address="Rua Um, 10",
            payment_method="Pix",
            items_json="[]",
            subtotal_cents=2_147_483_647,
            total_cents=2_147_483_647,
            delivery_fee_status="pending",
        )
        db.session.add(order)
        db.session.commit()
        self.login("manager@example.test", "Correct-Horse-Battery-2")

        response = self.client.post(
            f"/painel/pedidos/{order.id}/taxa", data={"delivery_fee": "0.01"},
        )
        self.assertEqual(response.status_code, 302)
        db.session.refresh(order)
        self.assertEqual(order.delivery_fee_status, "pending")
        self.assertEqual(order.delivery_fee_cents, 0)
        self.assertEqual(order.total_cents, 2_147_483_647)

    def test_database_text_limits_are_validated_before_writes(self):
        self.login("admin@example.test", "Correct-Horse-Battery-1")
        initial_restaurant_count = Restaurant.query.count()
        create_too_long_name = self.client.post("/admin/restaurantes", data={
            "name": "R" * 121,
            "slug": "name-too-long",
            "email": "new-restaurant@example.test",
            "password": "Another-Strong-Password-3",
            "plan": "basic",
        })
        self.assertEqual(create_too_long_name.status_code, 302)
        self.assertEqual(Restaurant.query.count(), initial_restaurant_count)

        long_email = f'{"a" * 243}@example.test'
        self.assertEqual(len(long_email), 256)
        create_too_long_email = self.client.post("/admin/restaurantes", data={
            "name": "Restaurante válido",
            "slug": "email-too-long",
            "email": long_email,
            "password": "Another-Strong-Password-3",
            "plan": "basic",
        })
        self.assertEqual(create_too_long_email.status_code, 302)
        self.assertEqual(Restaurant.query.count(), initial_restaurant_count)

        update_too_long_name = self.client.post(
            f"/admin/restaurantes/{self.restaurant.id}",
            data={"name": "R" * 121, "slug": "name-too-long", "plan": "premium"},
        )
        self.assertEqual(update_too_long_name.status_code, 400)
        db.session.refresh(self.restaurant)
        self.assertEqual(self.restaurant.name, "Restaurante de Demonstração")

    def test_profile_and_addon_lengths_are_validated(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        profile = self.client.post("/painel/perfil", data={
            "name": "R" * 121,
            "phone": "5511999999999",
        })
        self.assertEqual(profile.status_code, 302)
        db.session.refresh(self.restaurant)
        self.assertEqual(self.restaurant.name, "Restaurante de Demonstração")

        profile = self.client.post("/painel/perfil", data={
            "name": "Restaurante válido",
            "phone": "1" * 31,
        })
        self.assertEqual(profile.status_code, 302)
        db.session.refresh(self.restaurant)
        self.assertEqual(self.restaurant.phone, "5511999999999")

        addon = self.client.post(
            f"/painel/produtos/{self.product.id}/adicionais",
            data={"name": "A" * 81, "price": "1.00"},
        )
        self.assertEqual(addon.status_code, 400)
        self.assertEqual(self.product.addons, [])

    def test_delivery_rate_integrity_races_return_cleanly(self):
        self.restaurant.plan_id = Plan.query.filter_by(slug="professional").one().id
        db.session.commit()
        self.login("manager@example.test", "Correct-Horse-Battery-2")

        with patch(
            "app.restaurant.db.session.flush",
            side_effect=IntegrityError("INSERT", {}, Exception("unique")),
        ):
            response = self.client.post("/painel/entregas/taxas", data={
                "city": "Campinas", "state": "SP", "fee": "5.00",
            })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(DeliveryRate.query.count(), 0)

        rate = DeliveryRate(
            restaurant_id=self.restaurant.id,
            city="Campinas",
            city_key="campinas",
            state="SP",
            fee_cents=500,
        )
        db.session.add(rate)
        db.session.commit()
        with patch(
            "app.restaurant.db.session.commit",
            side_effect=IntegrityError("UPDATE", {}, Exception("unique")),
        ):
            response = self.client.post(
                f"/painel/entregas/taxas/{rate.id}",
                data={"city": "São Paulo", "state": "SP", "fee": "7.00"},
            )
        self.assertEqual(response.status_code, 302)
        db.session.refresh(rate)
        self.assertEqual(rate.city, "Campinas")
        self.assertEqual(rate.fee_cents, 500)

    def test_delivery_rate_is_city_normalized_and_calculated_server_side(self):
        self.restaurant.plan_id = Plan.query.filter_by(slug="professional").one().id
        db.session.add(DeliveryRate(
            restaurant_id=self.restaurant.id, city="São Paulo", city_key="sao paulo",
            state="SP", fee_cents=850,
        ))
        db.session.commit()

        quote = self.client.post(f"/api/restaurantes/{self.restaurant.slug}/cotacao", json={
            "fulfillment": "delivery",
            "delivery_city": "  SAO   PAULO ",
            "delivery_state": "sp",
            "items": [{"product_id": self.product.id, "quantity": 2, "unit_price": 1}],
        })
        self.assertEqual(quote.status_code, 200)
        self.assertEqual(quote.get_json()["delivery_fee_cents"], 850)
        self.assertEqual(quote.get_json()["total_cents"], 6030)
        self.assertFalse(quote.get_json()["delivery_fee_pending"])

        unmatched = self.client.post(f"/api/restaurantes/{self.restaurant.slug}/cotacao", json={
            "fulfillment": "delivery",
            "delivery_city": "Campinas",
            "delivery_state": "SP",
            "items": [{"product_id": self.product.id, "quantity": 1}],
        })
        self.assertEqual(unmatched.status_code, 200)
        self.assertIsNone(unmatched.get_json()["total_cents"])
        self.assertEqual(unmatched.get_json()["partial_total_cents"], 2590)
        self.assertTrue(unmatched.get_json()["delivery_fee_pending"])

    def test_unknown_city_delivery_order_stays_pending_until_fee_confirmation(self):
        db.session.add(DeliveryRate(
            restaurant_id=self.restaurant.id, city="São Paulo", city_key="sao paulo",
            state="SP", fee_cents=850,
        ))
        db.session.commit()
        payload = {
            "idempotency_key": "45cf1488-f4c3-4f92-9b96-bfd64e6bd77c",
            "customer_name": "Cliente",
            "customer_phone": "11987654321",
            "fulfillment": "delivery",
            "address": "Rua Um, 10",
            "delivery_city": "Campinas",
            "delivery_state": "SP",
            "payment_method": "Pix",
            "items": [{"product_id": self.product.id, "quantity": 1}],
        }
        response = self.client.post(
            f"/api/restaurantes/{self.restaurant.slug}/pedidos", json=payload,
        )
        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertIsNone(result["total_cents"])
        self.assertEqual(result["partial_total_cents"], 2590)
        self.assertTrue(result["delivery_fee_pending"])
        message = parse_qs(urlparse(result["whatsapp_url"]).query)["text"][0]
        self.assertIn("Taxa de entrega a confirmar", message)
        self.assertIn("Total parcial (sem taxa de entrega)", message)
        self.assertNotIn("\nTotal: R$ 25,90", message)

        order = Order.query.one()
        self.assertEqual(order.delivery_fee_status, "pending")
        self.assertEqual(order.total_cents, 2590)
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        blocked = self.client.post(
            f"/painel/pedidos/{order.id}/status",
            data={"status": "Concluído"},
        )
        self.assertEqual(blocked.status_code, 409)

        confirmed = self.client.post(
            f"/painel/pedidos/{order.id}/taxa", data={"delivery_fee": "10.00"},
        )
        self.assertEqual(confirmed.status_code, 302)
        db.session.refresh(order)
        self.assertEqual(order.delivery_fee_status, "confirmed")
        self.assertEqual(order.delivery_fee_cents, 1000)
        self.assertEqual(order.total_cents, 3590)
        self.assertTrue(AuditLog.query.filter_by(
            restaurant_id=self.restaurant.id,
            action="order.delivery_fee.confirmed",
        ).first())

    def test_order_rejects_products_from_another_restaurant(self):
        other = Restaurant(name="Outro", slug="outro", plan_id=self.basic.id, access_override="free")
        db.session.add(other)
        db.session.flush()
        category = Category(restaurant_id=other.id, name="Bebidas")
        db.session.add(category)
        db.session.flush()
        product = Product(restaurant_id=other.id, category_id=category.id, name="Suco", price_cents=1000)
        db.session.add(product)
        db.session.commit()
        response = self.client.post(f"/api/restaurantes/{self.restaurant.slug}/pedidos", json={
            "customer_name": "Cliente", "customer_phone": "11987654321",
            "fulfillment": "delivery", "address": "Rua Um", "payment_method": "Pix",
            "items": [{"product_id": product.id, "quantity": 1}],
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(self.restaurant.orders), 0)

    def test_order_idempotency_key_cannot_expose_another_restaurants_order(self):
        idempotency_key = "38b59629-15a4-4a56-8b2f-fab86d08cacc"
        other = Restaurant(
            name="Outro", slug="idempotency-other", plan_id=self.basic.id,
            access_override="free",
        )
        db.session.add(other)
        db.session.add(Order(
            restaurant_id=self.restaurant.id,
            customer_name="Cliente confidencial",
            customer_phone="11987654321",
            fulfillment="pickup",
            payment_method="Pix",
            items_json="[]",
            subtotal_cents=0,
            total_cents=0,
            idempotency_key=idempotency_key,
        ))
        db.session.commit()

        response = self.client.post(
            f"/api/restaurantes/{other.slug}/pedidos",
            json={"idempotency_key": idempotency_key},
        )
        self.assertEqual(response.status_code, 409)
        self.assertNotIn(b"Cliente confidencial", response.data)

    def test_database_rejects_product_and_payment_links_across_restaurants(self):
        other = Restaurant(
            name="Outro", slug="tenant-other", plan_id=self.basic.id,
            access_override="free",
        )
        db.session.add(other)
        db.session.flush()
        foreign_category = Category(restaurant_id=other.id, name="Outra categoria")
        db.session.add(foreign_category)
        db.session.flush()
        db.session.add(Product(
            restaurant_id=self.restaurant.id, category_id=foreign_category.id,
            name="Produto incompatível", price_cents=1000,
        ))
        with self.assertRaises(IntegrityError):
            db.session.commit()
        db.session.rollback()

        other = Restaurant(
            name="Outro", slug="tenant-payment-other", plan_id=self.basic.id,
            access_override="free",
        )
        db.session.add(other)
        db.session.flush()
        subscription = Subscription(
            restaurant_id=other.id, plan_id=self.basic.id, amount_cents=2000,
            status="authorized", external_reference="tenant-mismatch-subscription",
        )
        db.session.add(subscription)
        db.session.flush()
        db.session.add(Payment(
            provider_id="tenant-mismatch-payment", restaurant_id=self.restaurant.id,
            subscription_id=subscription.id, amount_cents=2000, status="approved",
        ))
        with self.assertRaises(IntegrityError):
            db.session.commit()
        db.session.rollback()

    def test_archiving_products_and_categories_preserves_records(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post(
            f"/painel/produtos/{self.product.id}/excluir",
        )
        self.assertEqual(response.status_code, 302)
        db.session.refresh(self.product)
        self.assertFalse(self.product.is_active)
        self.assertEqual(Product.query.filter_by(id=self.product.id).count(), 1)

        response = self.client.post(
            f"/painel/categorias/{self.category.id}/excluir",
        )
        self.assertEqual(response.status_code, 302)
        db.session.refresh(self.category)
        self.assertFalse(self.category.is_active)
        self.assertEqual(Category.query.filter_by(id=self.category.id).count(), 1)

        public_menu = self.client.get(f"/{self.restaurant.slug}")
        self.assertEqual(public_menu.status_code, 200)
        self.assertNotIn(self.product.name.encode(), public_menu.data)
        restored = self.client.post(
            f"/painel/categorias/{self.category.id}/restaurar",
        )
        self.assertEqual(restored.status_code, 302)
        db.session.refresh(self.category)
        self.assertTrue(self.category.is_active)

    def test_dashboard_and_reports_paginate_large_local_datasets(self):
        for number in range(30):
            db.session.add(Product(
                restaurant_id=self.restaurant.id, category_id=self.category.id,
                name=f"Produto {number:02d}", price_cents=1000,
            ))
            db.session.add(Order(
                restaurant_id=self.restaurant.id,
                customer_name=f"Cliente {number:02d}",
                customer_phone="11987654321",
                fulfillment="pickup",
                payment_method="Pix",
                items_json="[]",
                subtotal_cents=1200,
                total_cents=1200,
                status="Concluído",
            ))
        db.session.commit()
        self.login("manager@example.test", "Correct-Horse-Battery-2")

        dashboard = self.client.get("/painel/")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"products_page=2", dashboard.data)
        self.assertIn(b"completed_page=2", dashboard.data)
        second_product_page = self.client.get("/painel/?products_page=2")
        self.assertIn(b"Produto 29", second_product_page.data)
        second_history_page = self.client.get("/painel/?completed_page=2")
        self.assertIn(b"Cliente 00", second_history_page.data)

        reports = self.client.get("/painel/relatorios")
        self.assertEqual(reports.status_code, 200)
        self.assertIn(b"Pedidos registrados", reports.data)
        self.assertIn(b"page=2", reports.data)
        self.assertIn(b"R$ 360,00", reports.data)

    def test_basic_plan_cannot_exceed_category_limit(self):
        self.restaurant.plan_id = self.basic.id
        db.session.commit()
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        for number in range(2, 6):
            db.session.add(Category(restaurant_id=self.restaurant.id, name=f"Categoria {number}"))
        db.session.commit()
        response = self.client.post("/painel/categorias", data={"name": "Categoria 6"})
        self.assertEqual(response.status_code, 403)

    @patch("app.menu_import.pytesseract.image_to_string", return_value=(
        "Lanches\nX-Burger ........ R$ 25,90\nCoxinha"
    ))
    def test_menu_photo_upload_shows_name_price_and_blank_unrecognized_price(self, _ocr):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post("/painel/importar-foto/preview", data={
            "images": [self.menu_image_upload("cardapio.png")],
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"X-Burger", response.data)
        self.assertIn(b'value="25.90"', response.data)
        self.assertIn(b"Coxinha", response.data)
        self.assertIn(b'value="Lanches"', response.data)
        self.assertEqual(Product.query.filter_by(restaurant_id=self.restaurant.id).count(), 1)

    @patch("app.menu_import.pytesseract.image_to_string", side_effect=[
        "Lanches\nHamburguer R$ 29,90",
        "Lanches\nLimonada 8,50",
    ])
    def test_menu_photo_preview_accepts_multiple_images(self, ocr):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post("/painel/importar-foto/preview", data={
            "images": [
                self.menu_image_upload("pagina-1.png"),
                self.menu_image_upload("pagina-2.png"),
            ],
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Hamburguer", response.data)
        self.assertIn(b"Limonada", response.data)
        self.assertIn(b"pagina-1.png", response.data)
        self.assertIn(b"pagina-2.png", response.data)
        self.assertEqual(ocr.call_count, 2)

    @patch("app.menu_import.pytesseract.image_to_string", return_value="")
    def test_menu_photo_preview_handles_unreadable_images(self, _ocr):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post(
            "/painel/importar-foto/preview",
            data={"images": [self.menu_image_upload("apagado.png")]},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Nenhum produto foi reconhecido", response.data)
        self.assertEqual(Product.query.filter_by(restaurant_id=self.restaurant.id).count(), 1)

    def test_menu_photo_preview_rejects_non_image_files(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post(
            "/painel/importar-foto/preview",
            data={"images": [(io.BytesIO(b"not an image"), "../../invalid.png", "image/png")]},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"imagem v", response.data)
        self.assertEqual(Product.query.filter_by(restaurant_id=self.restaurant.id).count(), 1)

    def test_menu_photo_preview_enforces_per_image_size_limit(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post(
            "/painel/importar-foto/preview",
            data={"images": [(
                io.BytesIO(b"x" * (2 * 1024 * 1024 + 1)),
                "grande.png",
                "image/png",
            )]},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"no m\xc3\xa1ximo 2 MB", response.data)

    def test_menu_photo_confirmation_imports_edited_product_into_current_restaurant(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post("/painel/importar-foto/confirmar", data={
            "product_name": ["Nome corrigido"],
            "variation": [""],
            "price": ["31.25"],
            "category_name": ["Lanches"],
        })
        self.assertEqual(response.status_code, 302)
        imported = Product.query.filter_by(
            restaurant_id=self.restaurant.id,
            name="Nome corrigido",
        ).one()
        self.assertEqual(imported.price_cents, 3125)
        self.assertEqual(imported.category_id, self.category.id)

    def test_photo_preview_preserves_long_ocr_product_name_without_truncating(self):
        long_name = "Produto" + ("especial" * 20)
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        with patch(
            "app.menu_import.pytesseract.image_to_string",
            return_value=f"Lanches\n{long_name} R$ 4,50",
        ):
            response = self.client.post("/painel/importar-foto/preview", data={
                "files": [self.menu_image_upload("nome-longo.png")],
            })
        self.assertEqual(response.status_code, 200)
        self.assertIn(long_name.encode("utf-8"), response.data)
        self.assertIn(b"maxlength=\"255\"", response.data)
        self.assertNotIn(b"Nome muito longo", response.data)

    def test_import_confirmation_accepts_product_names_at_120_121_and_255(self):
        names = ["A" * 120, "B" * 121, "C" * 255]
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post("/painel/importar-foto/confirmar", data={
            "product_name": names,
            "variation": ["", "", ""],
            "price": ["4.50", "5.50", "6.50"],
            "category_name": ["Lanches", "Lanches", "Lanches"],
        })
        self.assertEqual(response.status_code, 302)
        for name in names:
            self.assertIsNotNone(Product.query.filter_by(
                restaurant_id=self.restaurant.id,
                name=name,
            ).first())

    def test_html_preview_keeps_overlong_and_incomplete_products_for_review(self):
        too_long_name = "L" * 256
        html = (
            "<script>const DATA = [{name:'Lanches',items:["
            f"{{d:'{too_long_name}',p:22}},"
            "{d:'',p:'preço desconhecido'},"
            "{p:8},"
            "{d:'Sem preço'}"
            "]}];</script>"
        )
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post("/painel/importar-foto/preview", data={
            "files": [self.menu_html_upload(html)],
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(too_long_name.encode("ascii"), response.data)
        self.assertIn(b"maxlength=\"255\"", response.data)
        self.assertIn(
            "Este nome é muito longo. Revise o texto para continuar.".encode("utf-8"),
            response.data,
        )
        self.assertIn(b"Nome vazio", response.data)
        self.assertIn(b"pre\xc3\xa7o v\xc3\xa1lido maior que zero", response.data)
        self.assertIn(b"Pre\xc3\xa7o ausente", response.data)
        self.assertIn(b"4 produto(s) encontrados", response.data)
        self.assertEqual(Product.query.filter_by(restaurant_id=self.restaurant.id).count(), 1)

    def test_invalid_import_rows_are_retained_until_user_corrects_or_removes_them(self):
        too_long_name = "X" * 256
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post("/painel/importar-foto/confirmar", data={
            "product_name": [too_long_name, "Produto válido"],
            "variation": ["", ""],
            "price": ["2.20", "4.50"],
            "category_name": ["Lanches", "Lanches"],
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn(too_long_name.encode("ascii"), response.data)
        self.assertIn(b"Produto v\xc3\xa1lido", response.data)
        self.assertIn(b"Revise os itens destacados", response.data)
        self.assertEqual(Product.query.filter_by(restaurant_id=self.restaurant.id).count(), 1)

        corrected_name = "X" * 255
        response = self.client.post("/painel/importar-foto/confirmar", data={
            "product_name": [corrected_name, "Produto válido"],
            "variation": ["", ""],
            "price": ["2.20", "4.50"],
            "category_name": ["Lanches", "Lanches"],
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            Product.query.filter_by(restaurant_id=self.restaurant.id).count(),
            3,
        )
        self.assertIsNotNone(Product.query.filter_by(
            restaurant_id=self.restaurant.id,
            name=corrected_name,
        ).first())

    def test_product_create_and_update_enforce_the_database_name_limit(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        accepted_name = "P" * 255
        created = self.client.post("/painel/produtos", data={
            "name": accepted_name,
            "price": "3.50",
            "category_id": str(self.category.id),
        })
        self.assertEqual(created.status_code, 302)
        created_product = Product.query.filter_by(
            restaurant_id=self.restaurant.id,
            name=accepted_name,
        ).one()

        rejected_create = self.client.post("/painel/produtos", data={
            "name": "P" * 256,
            "price": "3.50",
            "category_id": str(self.category.id),
        })
        self.assertEqual(rejected_create.status_code, 400)

        rejected_update = self.client.post(
            f"/painel/produtos/{created_product.id}",
            data={
                "name": "P" * 256,
                "price": "3.50",
                "category_id": str(self.category.id),
            },
        )
        self.assertEqual(rejected_update.status_code, 400)
        db.session.refresh(created_product)
        self.assertEqual(created_product.name, accepted_name)

    def test_product_name_migration_preserves_data_and_refuses_lossy_downgrade(self):
        migration_path = (
            Path(__file__).resolve().parents[1]
            / "migrations"
            / "versions"
            / "b62f9a4c7e31_expand_product_name_limit.py"
        )
        spec = importlib.util.spec_from_file_location(
            "expand_product_name_limit",
            migration_path,
        )
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = create_engine("sqlite://")
        try:
            with engine.begin() as connection:
                connection.exec_driver_sql(
                    "CREATE TABLE product (id INTEGER PRIMARY KEY, name VARCHAR(120) NOT NULL)"
                )
                connection.execute(
                    text("INSERT INTO product (id, name) VALUES (1, 'Produto existente')")
                )
                with Operations.context(MigrationContext.configure(connection)):
                    migration.upgrade()
                self.assertEqual(
                    connection.execute(text("SELECT name FROM product WHERE id=1")).scalar_one(),
                    "Produto existente",
                )
                self.assertEqual(
                    next(
                        column["type"].length
                        for column in inspect(connection).get_columns("product")
                        if column["name"] == "name"
                    ),
                    255,
                )
                connection.execute(text(
                    "INSERT INTO product (id, name) VALUES (2, :name)"
                ), {"name": "N" * 121})
                with self.assertRaises(RuntimeError):
                    with Operations.context(MigrationContext.configure(connection)):
                        migration.downgrade()
                self.assertEqual(
                    connection.execute(text("SELECT name FROM product WHERE id=2")).scalar_one(),
                    "N" * 121,
                )
                connection.execute(text("DELETE FROM product WHERE id=2"))
                with Operations.context(MigrationContext.configure(connection)):
                    migration.downgrade()
                self.assertEqual(
                    next(
                        column["type"].length
                        for column in inspect(connection).get_columns("product")
                        if column["name"] == "name"
                    ),
                    120,
                )
        finally:
            engine.dispose()

    @patch("app.menu_import.pytesseract.image_to_string")
    def test_html_import_parses_pontodosabor_data_prices_categories_and_variations(self, ocr):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post("/painel/importar-foto/preview", data={
            "files": [self.menu_html_upload(PONTODOSABOR_HTML)],
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"2 categoria(s) e 6 produto(s) encontrados", response.data)
        self.assertIn(b"Suco de laranja", response.data)
        self.assertIn("Água mineral".encode("utf-8"), response.data)
        self.assertIn(b"300ml", response.data)
        self.assertIn(b"500ml", response.data)
        self.assertIn(b"Meia por", response.data)
        self.assertIn(b'value="22.00"', response.data)
        self.assertIn(b'value="8.50"', response.data)
        self.assertIn(b'value="12.50"', response.data)
        self.assertIn(b'value="5.00"', response.data)
        ocr.assert_not_called()
        self.assertEqual(Product.query.filter_by(restaurant_id=self.restaurant.id).count(), 1)

    def test_html_import_without_products_reports_no_items(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post(
            "/painel/importar-foto/preview",
            data={"files": [self.menu_html_upload(
                "<html><script>const DATA = [{name:'Bebidas', items:[]}];</script></html>",
            )]},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Nenhum produto foi reconhecido", response.data)

    def test_malformed_html_is_reported_without_importing(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post(
            "/painel/importar-foto/preview",
            data={"files": [self.menu_html_upload(
                "<html><script>const DATA = [{name:'Bebidas', items:[",
            )]},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"N\xc3\xa3o foi poss\xc3\xadvel identificar produtos", response.data)
        self.assertEqual(Product.query.filter_by(restaurant_id=self.restaurant.id).count(), 1)

    def test_html_import_rejects_invalid_extension_and_oversized_file(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        invalid_extension = self.client.post(
            "/painel/importar-foto/preview",
            data={"files": [self.menu_html_upload(PONTODOSABOR_HTML, "menu.txt")]},
            follow_redirects=True,
        )
        self.assertEqual(invalid_extension.status_code, 200)
        self.assertIn(b"use JPG, JPEG, PNG", invalid_extension.data)

        oversized = self.client.post(
            "/painel/importar-foto/preview",
            data={"files": [self.menu_html_upload(
                b"x" * (2 * 1024 * 1024 + 1),
                "menu.html",
            )]},
            follow_redirects=True,
        )
        self.assertEqual(oversized.status_code, 200)
        self.assertIn(b"no m\xc3\xa1ximo 2 MB", oversized.data)

    def test_html_confirmation_saves_variants_and_categories_only_for_current_restaurant(self):
        other = Restaurant(name="Outro", slug="outro-menu-import", plan_id=self.basic.id)
        db.session.add(other)
        db.session.flush()
        other_category = Category(restaurant_id=other.id, name="Bebidas")
        db.session.add(other_category)
        db.session.commit()
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        preview = self.client.post("/painel/importar-foto/preview", data={
            "files": [self.menu_html_upload(PONTODOSABOR_HTML)],
        })
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(Product.query.filter_by(restaurant_id=self.restaurant.id).count(), 1)
        response = self.client.post("/painel/importar-foto/confirmar", data={
            "product_name": ["Refrigerante", "Refrigerante"],
            "variation": ["300ml", "500ml"],
            "price": ["8.50", "12.50"],
            "category_name": ["Bebidas", "Bebidas"],
        })
        self.assertEqual(response.status_code, 302)
        imported = Product.query.filter(
            Product.restaurant_id == self.restaurant.id,
            Product.name.in_(("Refrigerante (300ml)", "Refrigerante (500ml)")),
        ).order_by(Product.name).all()
        self.assertEqual(len(imported), 2)
        self.assertEqual({product.price_cents for product in imported}, {850, 1250})
        own_category = Category.query.filter_by(
            restaurant_id=self.restaurant.id,
            name="Bebidas",
        ).one()
        self.assertTrue(all(product.category_id == own_category.id for product in imported))
        self.assertEqual(
            Product.query.filter_by(restaurant_id=other.id).count(),
            0,
        )

    def test_html_preview_can_be_cancelled_without_creating_records(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post("/painel/importar-foto/preview", data={
            "files": [self.menu_html_upload(PONTODOSABOR_HTML)],
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Product.query.filter_by(restaurant_id=self.restaurant.id).count(), 1)
        self.assertEqual(self.client.get("/painel/importar-foto").status_code, 200)
        self.assertEqual(Product.query.filter_by(restaurant_id=self.restaurant.id).count(), 1)

    def test_html_confirmation_skips_duplicate_existing_products(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post("/painel/importar-foto/confirmar", data={
            "product_name": ["Hambúrguer"],
            "variation": [""],
            "price": ["25.90"],
            "category_name": ["Lanches"],
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"1 duplicado(s) ignorado(s)", response.data)
        self.assertEqual(Product.query.filter_by(restaurant_id=self.restaurant.id).count(), 1)

    def test_restaurant_manager_cannot_open_admin_panel(self):
        response = self.client.get("/admin/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/entrar", response.location)

        self.login("manager@example.test", "Correct-Horse-Battery-2")
        self.assertEqual(self.client.get("/admin/").status_code, 403)

    def test_admin_restaurant_and_public_pages_render(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        self.assertEqual(self.client.get("/painel/").status_code, 200)
        self.assertEqual(self.client.get("/restaurante-demo").status_code, 200)
        self.assertEqual(self.client.get("/cobranca/").status_code, 200)
        self.client.post("/sair")
        self.login("admin@example.test", "Correct-Horse-Battery-1")
        self.assertEqual(self.client.get("/admin/").status_code, 200)

    def test_public_menu_is_accessible_without_authentication(self):
        response = self.client.get("/restaurante-demo")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Hamb\xc3\xbarguer", response.data)

    def test_presentation_page_describes_platform_and_has_video_placeholders(self):
        response = self.client.get("/como-funciona")

        self.assertEqual(response.status_code, 200)
        for heading in (
            "Conhecendo a plataforma",
            "Cadastro e acesso",
            "Gerenciamento do cardápio",
            "Experiência dos clientes",
            "Gerenciamento do estabelecimento",
            "Benefícios no dia a dia",
        ):
            self.assertIn(heading.encode("utf-8"), response.data)
        self.assertEqual(response.data.count("Vídeo 16:9".encode("utf-8")), 5)
        self.assertIn(b"Capturas de tela", response.data)
        self.assertIn(b'href="/como-funciona"', self.client.get("/").data)

    def test_theme_toggle_is_available_before_and_after_login_and_persisted_by_script(self):
        login_page = self.client.get("/entrar")
        self.assertIn(b'data-theme-toggle', login_page.data)
        self.assertIn(b"cardapios-app-theme", login_page.data)

        theme_script = self.client.get("/static/app-theme.js")
        self.assertEqual(theme_script.status_code, 200)
        self.assertIn(b'localStorage.setItem("cardapios-app-theme", theme)', theme_script.data)
        theme_script.close()

        self.login("manager@example.test", "Correct-Horse-Battery-2")
        restaurant_page = self.client.get("/painel/")
        self.assertIn(b'data-theme-toggle', restaurant_page.data)
        self.client.post("/sair")

        self.login("admin@example.test", "Correct-Horse-Battery-1")
        admin_page = self.client.get("/admin/")
        self.assertIn(b'data-theme-toggle', admin_page.data)

    def test_vercel_public_assets_match_flask_static_files(self):
        project_root = Path(__file__).resolve().parents[1]
        for filename in ("style.css", "app-theme.js", "menu.js"):
            with self.subTest(asset=filename):
                app_asset = (project_root / "app" / "static" / filename).read_bytes()
                public_asset = (project_root / "public" / "static" / filename).read_bytes()
                self.assertEqual(public_asset, app_asset)

    def test_menu_script_shows_partial_total_when_delivery_fee_is_pending(self):
        project_root = Path(__file__).resolve().parents[1]
        menu_script = (
            project_root / "app" / "static" / "menu.js"
        ).read_text(encoding="utf-8")

        self.assertIn(
            "const total = result.delivery_fee_pending\n"
            "        ? `Parcial ${formatMoney(result.partial_total_cents)} · taxa a confirmar`\n"
            "        : formatMoney(result.total_cents);",
            menu_script,
        )
        self.assertIn(
            'document.getElementById("checkout-total-label").textContent = result.delivery_fee_pending',
            menu_script,
        )
        self.assertIn(
            "Pedido #${result.order_id} registrado com taxa de entrega pendente.",
            menu_script,
        )

    def test_restaurant_dashboard_link_uses_configured_app_base_url(self):
        self.app.config["APP_BASE_URL"] = "https://cardapios.example.test"
        self.login("manager@example.test", "Correct-Horse-Battery-2")

        response = self.client.get("/painel/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            b"https://cardapios.example.test/restaurante-demo",
            response.data,
        )
        self.assertNotIn(b"http://localhost:5000/restaurante-demo", response.data)

    def test_public_menu_hides_login_navigation(self):
        response = self.client.get("/restaurante-demo")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'>Entrar</a>', response.data)
        self.assertNotIn(b'href="/entrar"', response.data)
        self.assertIn(b'href="/">Card\xc3\xa1pios</a>', response.data)

    def test_login_route_and_autocomplete_attributes_remain_available(self):
        response = self.client.get("/entrar")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'name="email" autocomplete="username"', response.data)
        self.assertIn(b'name="password" autocomplete="current-password"', response.data)
        self.assertIn(b'href="/entrar">Entrar</a>', self.client.get("/").data)

        restaurant_login = self.login("manager@example.test", "Correct-Horse-Battery-2")
        self.assertEqual(restaurant_login.status_code, 302)
        self.assertIn("/painel/", restaurant_login.location)
        self.client.post("/sair")

        admin_login = self.login("admin@example.test", "Correct-Horse-Battery-1")
        self.assertEqual(admin_login.status_code, 302)
        self.assertIn("/admin/", admin_login.location)

    def test_six_themes_and_light_dark_mode_persist_to_public_menu(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        for key, definition in THEMES.items():
            response = self.client.post("/painel/personalizacao/paleta", data={
                "preset": key,
                "mode": "dark" if key == "modern-dark" else "light",
            })
            self.assertEqual(response.status_code, 302)
            saved = normalize_theme(json.loads(self.restaurant.theme_json))
            self.assertEqual(saved["preset"], key)
            self.assertEqual(saved["mode"], "dark" if key == "modern-dark" else "light")
            page = self.client.get("/restaurante-demo")
            self.assertEqual(page.status_code, 200)
            self.assertIn(f'data-preset="{key}"'.encode(), page.data)
            self.assertIn(f"--menu-primary:{definition['primary']};".encode(), page.data)

        self.client.post("/painel/personalizacao/paleta", data={
            "preset": "elegant",
            "mode": "dark",
        })
        dark_theme = normalize_theme(json.loads(self.restaurant.theme_json))
        self.assertEqual(dark_theme["mode"], "dark")
        self.assertEqual(dark_theme["background"], "#121917")
        dark_page = self.client.get("/restaurante-demo")
        self.assertIn(b'data-mode="dark"', dark_page.data)
        self.assertIn(b"--menu-background:#121917;", dark_page.data)
        self.client.get("/restaurante-demo")
        self.assertEqual(
            normalize_theme(json.loads(self.restaurant.theme_json))["background"],
            "#121917",
        )

    def test_existing_legacy_theme_colors_are_preserved(self):
        legacy = {
            "primary": "#24324A",
            "background": "#F1F3F8",
            "card": "#FFFFFF",
            "button": "#24324A",
        }
        self.restaurant.theme_json = json.dumps(legacy)
        db.session.commit()
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        page = self.client.get("/restaurante-demo")
        self.assertIn(b'data-preset="modern-dark"', page.data)
        self.assertIn(b'data-mode="light"', page.data)
        self.assertIn(b"--menu-background:#F1F3F8;", page.data)
        self.assertIn(b"--menu-primary:#24324A;", page.data)

    def test_custom_appearance_is_plan_gated_and_isolated_per_restaurant(self):
        other = Restaurant(
            name="Outro Restaurante", slug="outro-restaurante",
            plan_id=self.basic.id, access_override="free",
        )
        db.session.add(other)
        db.session.flush()
        other_user = User(
            email="other-manager@example.test", password="Correct-Horse-Battery-3",
            role="restaurant", restaurant_id=other.id,
        )
        db.session.add(other_user)
        self.restaurant.plan_id = Plan.query.filter_by(slug="professional").one().id
        db.session.commit()

        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post("/painel/personalizacao", data={
            "preset": "gourmet",
            "mode": "dark",
            "primary": "#123456",
            "secondary": "#234567",
            "background": "#111111",
            "text": "#EEEEEE",
            "button": "#345678",
            "highlight": "#F0B050",
            "card": "#222222",
            "logo_url": "",
        })
        self.assertEqual(response.status_code, 302)
        ponto_theme = normalize_theme(json.loads(self.restaurant.theme_json))
        self.assertEqual(ponto_theme["primary"], "#123456")
        self.assertEqual(ponto_theme["mode"], "dark")

        self.client.post("/sair")
        self.login("other-manager@example.test", "Correct-Horse-Battery-3")
        rejected = self.client.post("/painel/personalizacao", data={
            "preset": "modern-light",
            "mode": "light",
            "primary": "#000000",
            "secondary": "#000000",
            "background": "#FFFFFF",
            "text": "#000000",
            "button": "#000000",
            "highlight": "#FFFFFF",
            "card": "#FFFFFF",
        })
        self.assertEqual(rejected.status_code, 403)
        other_theme = normalize_theme(json.loads(other.theme_json))
        self.assertEqual(other_theme["preset"], "modern-light")
        self.assertNotEqual(other_theme["primary"], ponto_theme["primary"])
        self.assertEqual(
            normalize_theme(json.loads(self.restaurant.theme_json))["primary"],
            "#123456",
        )
        self.assertEqual(self.client.post("/painel/personalizacao/paleta", data={
            "preset": "vibrant",
            "mode": "light",
        }).status_code, 302)

    def test_premium_advanced_appearance_and_theme_restore(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post("/painel/personalizacao", data={
            "preset": "gourmet",
            "mode": "light",
            "primary": "#234567",
            "secondary": "#456789",
            "background": "#F0EEE8",
            "text": "#222222",
            "button": "#234567",
            "highlight": "#C08040",
            "card": "#FFFFFF",
            "logo_url": "",
            "banner_url": "https://example.test/banner.jpg",
            "menu_text": "Uma mensagem especial",
            "card_style": "square",
        })
        self.assertEqual(response.status_code, 302)
        theme = normalize_theme(json.loads(self.restaurant.theme_json))
        self.assertEqual(theme["banner_url"], "https://example.test/banner.jpg")
        self.assertEqual(theme["menu_text"], "Uma mensagem especial")
        self.assertEqual(theme["card_style"], "square")
        self.assertEqual(self.client.post("/painel/personalizacao/restaurar").status_code, 302)
        restored = normalize_theme(json.loads(self.restaurant.theme_json))
        self.assertEqual(restored["preset"], "modern-light")
        self.assertEqual(restored["mode"], "light")
        self.assertEqual(restored["primary"], THEMES["modern-light"]["primary"])
        self.assertEqual(restored["banner_url"], "")

    def test_restaurant_dashboard_exposes_complete_appearance_editor(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.get("/painel/")
        self.assertEqual(response.status_code, 200)
        for label in (
            "Aparência do Cardápio",
            "Moderno Claro",
            "Moderno Escuro",
            "Elegante",
            "Vibrante",
            "Minimalista",
            "Gourmet",
            "Salvar aparência",
            "Restaurar tema original",
            "Pré-visualização em tempo real",
        ):
            self.assertIn(label.encode(), response.data)
        self.assertIn(b'name="highlight"', response.data)
        self.assertIn(b'name="mode"', response.data)
        self.assertIn(b'theme-preview.js', response.data)
        self.assertIn(b'window.themePresets', response.data)

    def test_eight_character_password_is_hashed_and_can_log_in(self):
        password = "Abcdef12"
        self.admin.set_password(password)
        db.session.commit()
        self.assertNotEqual(self.admin.password_hash, password)
        self.assertTrue(self.admin.check_password(password))
        self.login(self.admin.email, password)
        self.assertEqual(self.client.get("/admin/").status_code, 200)

    def test_password_model_enforces_eight_to_256_characters(self):
        self.admin.set_password("Abcdef12")
        self.assertTrue(self.admin.check_password("Abcdef12"))
        with self.assertRaisesRegex(ValueError, "entre 8 e 256"):
            self.admin.set_password("Abc1234")
        with self.assertRaisesRegex(ValueError, "entre 8 e 256"):
            self.admin.set_password("A" * (MAX_PASSWORD_LENGTH + 1))
        self.assertEqual(MIN_PASSWORD_LENGTH, 8)

    def test_admin_panel_enforces_eight_character_password(self):
        self.login("admin@example.test", "Correct-Horse-Battery-1")
        dashboard = self.client.get("/admin/")
        self.assertIn(b'minlength="8"', dashboard.data)
        self.assertNotIn(b'minlength="12"', dashboard.data)
        response = self.client.post("/admin/restaurantes", data={
            "name": "Restaurante de Teste",
            "slug": "restaurante-teste",
            "email": "owner@example.test",
            "password": "Abc1234",
            "phone": "5511888888888",
            "plan": "professional",
        })
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(Restaurant.query.filter_by(slug="restaurante-teste").first())
        response = self.client.post("/admin/restaurantes", data={
            "name": "Restaurante de Teste",
            "slug": "restaurante-teste",
            "email": "owner@example.test",
            "password": "Abcdef12",
            "phone": "5511888888888",
            "plan": "professional",
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.query.filter_by(email="owner@example.test").one().check_password("Abcdef12"))

    def test_restaurant_access_reset_accepts_eight_characters_and_rejects_seven(self):
        self.login("admin@example.test", "Correct-Horse-Battery-1")
        original_hash = self.manager.password_hash
        short = self.client.post(
            f"/admin/restaurantes/{self.restaurant.id}/acesso",
            data={"email": self.manager.email, "password": "Abc1234"},
        )
        self.assertEqual(short.status_code, 302)
        self.assertEqual(self.manager.password_hash, original_hash)
        accepted = self.client.post(
            f"/admin/restaurantes/{self.restaurant.id}/acesso",
            data={"email": self.manager.email, "password": "Abcdef12"},
        )
        self.assertEqual(accepted.status_code, 302)
        self.assertTrue(self.manager.check_password("Abcdef12"))

    def test_admin_can_create_partner_and_manual_courtesy(self):
        self.login("admin@example.test", "Correct-Horse-Battery-1")
        response = self.client.post("/admin/restaurantes", data={
            "name": "Restaurante de Teste",
            "slug": "restaurante-teste",
            "email": "owner@example.test",
            "password": "Another-Strong-Password-3",
            "phone": "5511888888888",
            "plan": "professional",
            "courtesy": "yes",
        })
        self.assertEqual(response.status_code, 302)
        partner = Restaurant.query.filter_by(slug="restaurante-teste").one()
        self.assertEqual(partner.access_override, "free")
        self.assertEqual(partner.plan.slug, "professional")
        self.assertTrue(can_access_menu(partner))
        self.assertTrue(User.query.filter_by(email="owner@example.test").one().check_password(
            "Another-Strong-Password-3"
        ))

    def test_admin_can_set_edit_and_clear_restaurant_due_date_with_audit(self):
        self.login("admin@example.test", "Correct-Horse-Battery-1")
        endpoint = f"/admin/restaurantes/{self.restaurant.id}/vencimento"
        first_date = date(2026, 12, 15)
        response = self.client.post(endpoint, data={
            "subscription_due_date": first_date.isoformat(),
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.restaurant.subscription_due_date, first_date)

        updated_date = date(2027, 1, 5)
        response = self.client.post(endpoint, data={
            "subscription_due_date": updated_date.isoformat(),
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.restaurant.subscription_due_date, updated_date)
        latest_audit = AuditLog.query.filter_by(
            action="restaurant.subscription_due_date.updated",
            target_id=str(self.restaurant.id),
        ).order_by(AuditLog.created_at.desc()).first()
        self.assertEqual(latest_audit.actor_id, self.admin.id)
        self.assertEqual(
            json.loads(latest_audit.details_json),
            {
                "previous_due_date": first_date.isoformat(),
                "due_date": updated_date.isoformat(),
            },
        )

        cleared = self.client.post(endpoint, data={"subscription_due_date": ""})
        self.assertEqual(cleared.status_code, 302)
        self.assertIsNone(self.restaurant.subscription_due_date)
        invalid = self.client.post(endpoint, data={
            "subscription_due_date": "not-a-date",
        })
        self.assertEqual(invalid.status_code, 400)

    @patch("app.admin._today_local", return_value=date(2026, 6, 1))
    def test_admin_dashboard_groups_due_date_warnings_without_blocking(self, _today):
        due_dates = {
            "due-overdue": date(2026, 5, 31),
            "due-today": date(2026, 6, 1),
            "due-three-days": date(2026, 6, 4),
            "due-seven-days": date(2026, 6, 8),
        }
        restaurants = {}
        for slug, due_date in due_dates.items():
            restaurant = Restaurant(
                name=slug,
                slug=slug,
                plan_id=self.basic.id,
                access_override="free",
                subscription_due_date=due_date,
            )
            db.session.add(restaurant)
            restaurants[slug] = restaurant
        db.session.commit()
        self.login("admin@example.test", "Correct-Horse-Battery-1")

        response = self.client.get("/admin/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Vencidos", response.data)
        self.assertIn(b"Vencem hoje", response.data)
        self.assertIn(b"Vencem em at\xc3\xa9 3 dias", response.data)
        self.assertIn(b"Vencem em at\xc3\xa9 7 dias", response.data)
        self.assertIn(b"Sem vencimento definido", response.data)
        for slug in due_dates:
            self.assertIn(slug.encode(), response.data)
            self.assertNotEqual(restaurants[slug].access_override, "blocked")
            self.assertTrue(can_access_menu(restaurants[slug]))

    def test_overdue_date_never_blocks_a_manually_active_restaurant(self):
        self.restaurant.subscription_due_date = date(2020, 1, 1)
        self.restaurant.access_override = "free"
        db.session.commit()
        self.assertTrue(can_access_menu(self.restaurant))
        response = self.client.get(f"/{self.restaurant.slug}")
        self.assertEqual(response.status_code, 200)

    def test_manual_block_and_unblock_preserve_access_and_restaurant_data(self):
        order = Order(
            restaurant_id=self.restaurant.id,
            customer_name="Cliente Teste",
            customer_phone="5511999999999",
            fulfillment="pickup",
            payment_method="Pix",
            items_json="[]",
            subtotal_cents=1000,
            total_cents=1000,
        )
        self.restaurant.theme_json = '{"primary":"#123456"}'
        db.session.add(order)
        db.session.commit()
        original_product_ids = [
            item.id for item in Product.query.filter_by(
                restaurant_id=self.restaurant.id,
            ).all()
        ]
        original_order_id = order.id
        original_theme = self.restaurant.theme_json
        self.login("admin@example.test", "Correct-Horse-Battery-1")

        blocked = self.client.post(
            f"/admin/restaurantes/{self.restaurant.id}/bloquear",
            data={"reason": "Fatura pendente"},
        )
        self.assertEqual(blocked.status_code, 302)
        self.assertEqual(self.restaurant.access_override, "blocked")
        self.assertFalse(can_access_menu(self.restaurant))
        block_record = AuditLog.query.filter_by(
            action="restaurant.access.blocked",
            target_id=str(self.restaurant.id),
        ).one()
        self.assertEqual(block_record.actor_id, self.admin.id)
        self.assertEqual(json.loads(block_record.details_json)["reason"], "Fatura pendente")

        public = self.client.get(f"/{self.restaurant.slug}")
        self.assertEqual(public.status_code, 503)
        self.assertIn(b"Servi\xc3\xa7o temporariamente indispon\xc3\xadvel", public.data)
        self.client.post("/sair")
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        panel = self.client.get("/painel/")
        self.assertEqual(panel.status_code, 403)
        self.assertIn(b"acesso ao painel deste restaurante", panel.data)

        self.client.post("/sair")
        self.login("admin@example.test", "Correct-Horse-Battery-1")
        self.assertEqual(self.client.get("/admin/").status_code, 200)
        unblocked = self.client.post(
            f"/admin/restaurantes/{self.restaurant.id}/desbloquear",
        )
        self.assertEqual(unblocked.status_code, 302)
        self.assertEqual(self.restaurant.access_override, "free")
        self.assertTrue(can_access_menu(self.restaurant))
        self.assertEqual(
            [item.id for item in Product.query.filter_by(
                restaurant_id=self.restaurant.id,
            ).all()],
            original_product_ids,
        )
        self.assertEqual(Order.query.filter_by(id=original_order_id).count(), 1)
        self.assertEqual(self.restaurant.theme_json, original_theme)
        history = self.client.get("/admin/")
        self.assertIn(b"Fatura pendente", history.data)
        self.assertIn(b"Restaurante desbloqueado", history.data)
        self.assertEqual(
            AuditLog.query.filter_by(
                action="restaurant.access.unblocked",
                target_id=str(self.restaurant.id),
            ).count(),
            1,
        )

        self.client.post("/sair")
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        self.assertEqual(self.client.get("/painel/").status_code, 200)
        self.assertEqual(
            self.client.get(f"/{self.restaurant.slug}").status_code,
            200,
        )

    def test_restaurant_user_cannot_change_due_date_or_block_status(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        due_date = date(2027, 2, 1)
        responses = (
            self.client.post(
                f"/admin/restaurantes/{self.restaurant.id}/vencimento",
                data={"subscription_due_date": due_date.isoformat()},
            ),
            self.client.post(
                f"/admin/restaurantes/{self.restaurant.id}/bloquear",
                data={"reason": "Unauthorized"},
            ),
            self.client.post(
                f"/admin/restaurantes/{self.restaurant.id}/desbloquear",
            ),
        )
        self.assertTrue(all(response.status_code == 403 for response in responses))
        self.assertIsNone(self.restaurant.subscription_due_date)
        self.assertEqual(self.restaurant.access_override, "free")
        self.assertEqual(
            AuditLog.query.filter(
                AuditLog.action.in_((
                    "restaurant.subscription_due_date.updated",
                    "restaurant.access.blocked",
                    "restaurant.access.unblocked",
                )),
            ).count(),
            0,
        )

    def test_due_date_migration_preserves_existing_rows_and_refuses_data_loss(self):
        migration_path = (
            Path(__file__).resolve().parents[1]
            / "migrations"
            / "versions"
            / "d14f8c7a6b22_add_restaurant_subscription_due_date.py"
        )
        spec = importlib.util.spec_from_file_location(
            "add_restaurant_subscription_due_date",
            migration_path,
        )
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = create_engine("sqlite://")
        try:
            with engine.begin() as connection:
                connection.exec_driver_sql(
                    "CREATE TABLE restaurant (id INTEGER PRIMARY KEY, name VARCHAR(120) NOT NULL)"
                )
                connection.exec_driver_sql(
                    "INSERT INTO restaurant (id, name) VALUES (1, 'Existente')"
                )
                with Operations.context(MigrationContext.configure(connection)):
                    migration.upgrade()
                self.assertEqual(
                    connection.execute(text(
                        "SELECT name, subscription_due_date FROM restaurant WHERE id=1"
                    )).one(),
                    ("Existente", None),
                )
                connection.execute(text(
                    "UPDATE restaurant SET subscription_due_date=:due_date WHERE id=1"
                ), {"due_date": date(2027, 1, 1).isoformat()})
                with self.assertRaises(RuntimeError):
                    with Operations.context(MigrationContext.configure(connection)):
                        migration.downgrade()
                self.assertEqual(
                    connection.execute(text(
                        "SELECT subscription_due_date FROM restaurant WHERE id=1"
                    )).scalar_one(),
                    "2027-01-01",
                )
                connection.execute(text(
                    "UPDATE restaurant SET subscription_due_date=NULL WHERE id=1"
                ))
                with Operations.context(MigrationContext.configure(connection)):
                    migration.downgrade()
                self.assertNotIn(
                    "subscription_due_date",
                    {column["name"] for column in inspect(connection).get_columns("restaurant")},
                )
        finally:
            engine.dispose()

    def test_signed_webhook_rejects_body_id_mismatch(self):
        self.app.config["MERCADOPAGO_SANDBOX_ACCESS_TOKEN"] = "APP_USR-test-token"
        timestamp = str(int(datetime.now(timezone.utc).timestamp()))
        request_id, signed_id = "request-mismatch", "123"
        response = self.client.post(
            f"/cobranca/webhook?data.id={signed_id}&type=subscription_preapproval",
            json={"type": "subscription_preapproval", "data": {"id": "456"}},
            headers=self.signed_webhook_headers(timestamp, request_id, signed_id),
        )
        self.assertEqual(response.status_code, 400)

    def test_security_headers_are_present(self):
        response = self.client.get("/")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")

    def test_seed_never_bootstraps_an_administrator(self):
        with patch.dict(os.environ, {
            "ADMIN_EMAIL": "unauthorized@example.test",
            "ADMIN_PASSWORD": "A-long-temporary-password-123",
        }):
            seed_initial_data(self.app)
        self.assertIsNone(User.query.filter_by(role="superadmin", email="unauthorized@example.test").first())

    def test_admin_bootstrap_is_one_time_and_stores_only_password_hash(self):
        db.session.delete(self.admin)
        db.session.commit()
        runner = self.app.test_cli_runner()
        too_short_credentials = {
            "ADMIN_EMAIL": "new-admin@example.test",
            "ADMIN_PASSWORD": "Abc1234",
        }
        with patch.dict(os.environ, too_short_credentials):
            rejected = runner.invoke(args=["create-admin"])
        self.assertNotEqual(rejected.exit_code, 0)
        self.assertEqual(User.query.filter_by(role="superadmin").count(), 0)
        credentials = {
            "ADMIN_EMAIL": "new-admin@example.test",
            "ADMIN_PASSWORD": "Abcdef12",
        }
        with patch.dict(os.environ, credentials):
            result = runner.invoke(args=["create-admin"])
        self.assertEqual(result.exit_code, 0, result.output or repr(result.exception))
        user = User.query.filter_by(email=credentials["ADMIN_EMAIL"]).one()
        self.assertEqual(user.role, "superadmin")
        self.assertNotEqual(user.password_hash, credentials["ADMIN_PASSWORD"])
        self.assertTrue(user.check_password(credentials["ADMIN_PASSWORD"]))
        with patch.dict(os.environ, credentials):
            second = runner.invoke(args=["create-admin"])
        self.assertNotEqual(second.exit_code, 0)
        self.assertEqual(User.query.filter_by(role="superadmin").count(), 1)

    def test_password_rotation_updates_only_existing_matching_admin(self):
        admin = User.query.filter_by(role="superadmin").one()
        original_hash = admin.password_hash
        new_password = "Abcdef12"
        runner = self.app.test_cli_runner()
        with patch.dict(os.environ, {
            "ADMIN_EMAIL": admin.email,
            "ADMIN_PASSWORD": new_password,
        }):
            result = runner.invoke(args=["rotate-admin-password"])
        self.assertEqual(result.exit_code, 0, result.output or repr(result.exception))
        db.session.refresh(admin)
        self.assertNotEqual(admin.password_hash, original_hash)
        self.assertTrue(admin.check_password(new_password))
        self.assertFalse(admin.check_password("Correct-Horse-Battery-1"))
        self.assertEqual(User.query.filter_by(role="superadmin").count(), 1)

        current_hash = admin.password_hash
        with patch.dict(os.environ, {
            "ADMIN_EMAIL": "other@example.test",
            "ADMIN_PASSWORD": "Different-Admin-Password-987",
        }):
            rejected = runner.invoke(args=["rotate-admin-password"])
        self.assertNotEqual(rejected.exit_code, 0)
        db.session.refresh(admin)
        self.assertEqual(admin.password_hash, current_hash)

    def test_demo_restaurant_command_enforces_premium_courtesy_and_audits_changes(self):
        self.restaurant.plan_id = self.basic.id
        self.restaurant.access_override = "blocked"
        self.restaurant.courtesy = False
        self.restaurant.is_active = False
        db.session.commit()
        result = self.app.test_cli_runner().invoke(args=["configure-demo-restaurant"])
        self.assertEqual(result.exit_code, 0, result.output)
        db.session.refresh(self.restaurant)
        self.assertEqual(self.restaurant.plan.slug, "premium")
        self.assertEqual(self.restaurant.access_override, "free")
        self.assertTrue(self.restaurant.courtesy)
        self.assertTrue(self.restaurant.is_active)
        from app.models import AuditLog
        self.assertEqual(AuditLog.query.filter_by(
            action="restaurant.initial_courtesy_configured",
        ).count(), 1)

    def test_webhook_signature_matches_mercado_pago_manifest(self):
        timestamp = str(int(datetime.now(timezone.utc).timestamp()))
        request_id, resource_id = "request-123", "998877"
        with self.app.test_request_context(
            f"/cobranca/webhook?data.id={resource_id}",
            headers=self.signed_webhook_headers(timestamp, request_id, resource_id),
        ):
            self.assertTrue(valid_signature(request, "webhook-test-secret"))
            self.assertFalse(valid_signature(request, "incorrect-secret"))

    def test_webhook_signature_accepts_recent_timestamp(self):
        now = 1_798_000_000
        timestamp = str(now - 299)
        with patch("app.billing.time.time", return_value=now):
            with self.app.test_request_context(
                "/cobranca/webhook?data.id=998877",
                headers=self.signed_webhook_headers(timestamp, "recent-request", "998877"),
            ):
                self.assertTrue(valid_signature(request, "webhook-test-secret"))

    def test_webhook_signature_rejects_expired_timestamp(self):
        now = 1_798_000_000
        timestamp = str(now - 301)
        with patch("app.billing.time.time", return_value=now):
            with self.app.test_request_context(
                "/cobranca/webhook?data.id=998877",
                headers=self.signed_webhook_headers(timestamp, "expired-request", "998877"),
            ):
                self.assertFalse(valid_signature(request, "webhook-test-secret"))

    def test_webhook_signature_rejects_timestamp_too_far_in_future(self):
        now = 1_798_000_000
        timestamp = str(now + 301)
        with patch("app.billing.time.time", return_value=now):
            with self.app.test_request_context(
                "/cobranca/webhook?data.id=998877",
                headers=self.signed_webhook_headers(timestamp, "future-request", "998877"),
            ):
                self.assertFalse(valid_signature(request, "webhook-test-secret"))

    def test_webhook_signature_rejects_missing_timestamp(self):
        with self.app.test_request_context(
            "/cobranca/webhook?data.id=998877",
            headers=self.signed_webhook_headers("", "missing-ts-request", "998877"),
        ):
            self.assertFalse(valid_signature(request, "webhook-test-secret"))

    def test_webhook_signature_rejects_invalid_timestamp_format(self):
        now = 1_798_000_000
        timestamp = "not-a-timestamp"
        with patch("app.billing.time.time", return_value=now):
            with self.app.test_request_context(
                "/cobranca/webhook?data.id=998877",
                headers=self.signed_webhook_headers(timestamp, "invalid-ts-request", "998877"),
            ):
                self.assertFalse(valid_signature(request, "webhook-test-secret"))

    def post_mocked_payment_webhook(
        self, currency=None, include_currency=True, provider_status="approved",
        amount=19.90, resource_id="payment-webhook-id", action="payment.updated",
        create_subscription=True, provider_response=_NO_PROVIDER_RESPONSE,
    ):
        if create_subscription:
            self.create_authorized_basic_subscription()
        provider = {
            "id": resource_id,
            "preapproval_id": "preapproval-webhook",
            "external_reference": "external-webhook-reference",
            "status": provider_status,
            "transaction_amount": amount,
            "date_approved": datetime.now(timezone.utc).isoformat(),
        }
        if include_currency:
            provider["currency_id"] = currency
        if provider_response is not _NO_PROVIDER_RESPONSE:
            provider = provider_response
        timestamp = str(int(datetime.now(timezone.utc).timestamp()))
        with patch.dict(self.app.config, {
            "MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token",
            "MERCADOPAGO_PRODUCTION_ACCESS_TOKEN": "APP_USR-production-token",
            "MERCADOPAGO_PRODUCTION_WEBHOOK_SECRET": "production-webhook-secret",
        }):
            with patch(
                "app.billing.fetch_provider_resource",
                return_value=provider,
            ) as fetch:
                response = self.client.post(
                    f"/cobranca/webhook?data.id={resource_id}&type=payment",
                    json={
                        "type": "payment",
                        "action": action,
                        "data": {"id": resource_id},
                    },
                    headers=self.signed_webhook_headers(
                        timestamp, "payment-webhook-request", resource_id,
                    ),
                )
        fetch.assert_called_once_with(f"v1/payments/{resource_id}", "APP_USR-test-token")
        return response

    def post_mocked_subscription_webhook(self, provider, action):
        resource_id = provider["id"]
        timestamp = str(int(datetime.now(timezone.utc).timestamp()))
        with patch.dict(self.app.config, {
            "MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token",
            "MERCADOPAGO_PRODUCTION_ACCESS_TOKEN": "APP_USR-production-token",
            "MERCADOPAGO_PRODUCTION_WEBHOOK_SECRET": "production-webhook-secret",
        }):
            with patch("app.billing.fetch_provider_resource", return_value=provider) as fetch:
                response = self.client.post(
                    f"/cobranca/webhook?data.id={resource_id}&type=subscription_preapproval",
                    json={
                        "type": "subscription_preapproval",
                        "action": action,
                        "data": {"id": resource_id},
                    },
                    headers=self.signed_webhook_headers(
                        timestamp, f"subscription-request-{action}", resource_id,
                    ),
                )
        fetch.assert_called_once_with(
            f"preapproval/{resource_id}", "APP_USR-test-token",
        )
        return response

    def test_payment_webhook_accepts_explicit_brl_and_grants_access(self):
        response = self.post_mocked_payment_webhook("BRL")
        self.assertEqual(response.status_code, 200)
        payment = Payment.query.filter_by(provider_id="payment-webhook-id").one()
        self.assertEqual(payment.currency, "BRL")
        self.assertEqual(payment.status, "approved")
        self.assertTrue(can_access_menu(self.restaurant))

    def test_payment_webhook_rejects_missing_currency_without_granting_access(self):
        response = self.post_mocked_payment_webhook(include_currency=False)
        self.assertEqual(response.status_code, 200)
        payment = Payment.query.filter_by(provider_id="payment-webhook-id").one()
        self.assertEqual(payment.currency, "")
        self.assertEqual(payment.status, "currency_mismatch:approved")
        self.assertFalse(can_access_menu(self.restaurant))

    def test_payment_webhook_rejects_non_brl_currency_without_granting_access(self):
        response = self.post_mocked_payment_webhook("USD")
        self.assertEqual(response.status_code, 200)
        payment = Payment.query.filter_by(provider_id="payment-webhook-id").one()
        self.assertEqual(payment.currency, "USD")
        self.assertEqual(payment.status, "currency_mismatch:approved")
        self.assertFalse(can_access_menu(self.restaurant))

    def test_payment_webhook_rejects_overlong_currency_without_database_error(self):
        response = self.post_mocked_payment_webhook("TOO-LONG!")
        self.assertEqual(response.status_code, 200)
        payment = Payment.query.filter_by(provider_id="payment-webhook-id").one()
        self.assertEqual(payment.currency, "")
        self.assertEqual(payment.status, "currency_mismatch:approved")
        self.assertFalse(can_access_menu(self.restaurant))

    def test_non_approved_payment_statuses_do_not_grant_access(self):
        create_subscription = True
        for status in ("pending", "rejected", "cancelled", "refunded", "charged_back"):
            with self.subTest(status=status):
                response = self.post_mocked_payment_webhook(
                    "BRL", provider_status=status,
                    resource_id=f"payment-{status}",
                    create_subscription=create_subscription,
                )
                create_subscription = False
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    Payment.query.filter_by(provider_id=f"payment-{status}").one().status,
                    status,
                )
                self.assertFalse(can_access_menu(self.restaurant))

    def test_payment_amount_mismatch_does_not_grant_access(self):
        response = self.post_mocked_payment_webhook("BRL", amount=18.90)
        self.assertEqual(response.status_code, 200)
        payment = Payment.query.filter_by(provider_id="payment-webhook-id").one()
        self.assertEqual(payment.status, "amount_mismatch:approved")
        self.assertFalse(can_access_menu(self.restaurant))

    def test_authorized_subscription_webhook_does_not_grant_access_without_payment(self):
        subscription = self.create_authorized_basic_subscription()
        provider = {
            "id": subscription.provider_id,
            "external_reference": subscription.external_reference,
            "status": "authorized",
            "auto_recurring": {
                "transaction_amount": 19.90,
                "currency_id": "BRL",
                "frequency": 1,
                "frequency_type": "months",
            },
        }
        response = self.post_mocked_subscription_webhook(provider, "subscription.updated")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(subscription.status, "authorized")
        self.assertFalse(can_access_menu(self.restaurant))

    def test_mismatched_open_subscription_is_quarantined_and_still_blocks_duplicates(self):
        subscription = self.create_authorized_basic_subscription()
        provider = {
            "id": subscription.provider_id,
            "external_reference": subscription.external_reference,
            "status": "authorized",
            "auto_recurring": {
                "transaction_amount": 9.99,
                "currency_id": "BRL",
                "frequency": 1,
                "frequency_type": "months",
            },
        }
        response = self.post_mocked_subscription_webhook(provider, "subscription.updated")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(subscription.status, "paused")
        self.assertFalse(can_access_menu(self.restaurant))
        with patch.dict(self.app.config, {"MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token"}):
            with patch("app.billing.requests.post") as create_preapproval:
                self.login("manager@example.test", "Correct-Horse-Battery-2")
                checkout = self.client.post(
                    "/cobranca/checkout", data={"plan": "basic"},
                )
        self.assertEqual(checkout.status_code, 409)
        create_preapproval.assert_not_called()

    def test_stale_authorized_subscription_event_cannot_reopen_cancelled_subscription(self):
        subscription = self.create_authorized_basic_subscription()
        cancelled = {
            "id": subscription.provider_id,
            "external_reference": subscription.external_reference,
            "status": "cancelled",
            "auto_recurring": {
                "transaction_amount": 19.90,
                "currency_id": "BRL",
                "frequency": 1,
                "frequency_type": "months",
            },
        }
        response = self.post_mocked_subscription_webhook(cancelled, "subscription.cancelled")
        self.assertEqual(response.status_code, 200)
        stale_authorized = {**cancelled, "status": "authorized"}
        response = self.post_mocked_subscription_webhook(
            stale_authorized, "subscription.updated",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(subscription.status, "cancelled")
        self.assertFalse(can_access_menu(self.restaurant))

    def test_confirmed_cancellation_releases_open_slot_for_new_subscription(self):
        previous = self.create_authorized_basic_subscription()
        cancelled = {
            "id": previous.provider_id,
            "external_reference": previous.external_reference,
            "status": "cancelled",
            "auto_recurring": {
                "transaction_amount": 19.90,
                "currency_id": "BRL",
                "frequency": 1,
                "frequency_type": "months",
            },
        }
        response = self.post_mocked_subscription_webhook(
            cancelled, "subscription.cancelled",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(previous.status, "cancelled")

        self.login("manager@example.test", "Correct-Horse-Battery-2")
        provider_response = Mock()
        provider_response.json.return_value = {
            "id": "replacement-preapproval",
            "init_point": "https://www.mercadopago.com.br/subscriptions/replacement",
        }
        with patch.dict(self.app.config, {
            "MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token",
        }):
            with patch("app.billing.requests.post", return_value=provider_response) as create_preapproval:
                checkout = self.client.post(
                    "/cobranca/checkout", data={"plan": "basic"},
                )

        self.assertEqual(checkout.status_code, 303)
        self.assertEqual(Subscription.query.filter_by(restaurant_id=self.restaurant.id).count(), 2)
        replacement = Subscription.query.filter_by(
            provider_id="replacement-preapproval",
        ).one()
        self.assertNotEqual(replacement.external_reference, previous.external_reference)
        create_preapproval.assert_called_once()

    def test_duplicate_payment_notification_is_idempotent(self):
        first = self.post_mocked_payment_webhook("BRL")
        self.assertEqual(first.status_code, 200)
        timestamp = str(int(datetime.now(timezone.utc).timestamp()))
        with patch.dict(self.app.config, {"MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token"}):
            with patch("app.billing.fetch_provider_resource") as fetch:
                second = self.client.post(
                    "/cobranca/webhook?data.id=payment-webhook-id&type=payment",
                    json={"type": "payment", "action": "payment.updated",
                          "data": {"id": "payment-webhook-id"}},
                    headers=self.signed_webhook_headers(
                        timestamp, "payment-webhook-request", "payment-webhook-id",
                    ),
                )
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.json["duplicate"])
        fetch.assert_not_called()
        self.assertEqual(Payment.query.filter_by(provider_id="payment-webhook-id").count(), 1)
        self.assertEqual(WebhookEvent.query.count(), 1)
        self.assertTrue(can_access_menu(self.restaurant))

    def test_older_payment_notification_cannot_revert_approved_payment(self):
        approved = self.post_mocked_payment_webhook("BRL")
        self.assertEqual(approved.status_code, 200)
        stale_pending = self.post_mocked_payment_webhook(
            "BRL", provider_status="pending", create_subscription=False,
            action="payment.created",
        )
        self.assertEqual(stale_pending.status_code, 200)
        payment = Payment.query.filter_by(provider_id="payment-webhook-id").one()
        self.assertEqual(payment.status, "approved")
        self.assertTrue(can_access_menu(self.restaurant))

    def test_refunded_payment_cannot_be_reverted_to_approved(self):
        refunded = self.post_mocked_payment_webhook(
            "BRL", provider_status="refunded",
        )
        self.assertEqual(refunded.status_code, 200)
        stale_approval = self.post_mocked_payment_webhook(
            "BRL", provider_status="approved", create_subscription=False,
            action="payment.created",
        )
        self.assertEqual(stale_approval.status_code, 200)
        payment = Payment.query.filter_by(provider_id="payment-webhook-id").one()
        self.assertEqual(payment.status, "refunded")
        self.assertFalse(can_access_menu(self.restaurant))

    def test_payment_lookup_failure_does_not_persist_or_grant_access(self):
        self.create_authorized_basic_subscription()
        timestamp = str(int(datetime.now(timezone.utc).timestamp()))
        with patch.dict(self.app.config, {"MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token"}):
            with patch(
                "app.billing.fetch_provider_resource",
                side_effect=requests.Timeout("simulated timeout"),
            ):
                response = self.client.post(
                    "/cobranca/webhook?data.id=payment-timeout&type=payment",
                    json={"type": "payment", "action": "payment.updated",
                          "data": {"id": "payment-timeout"}},
                    headers=self.signed_webhook_headers(
                        timestamp, "payment-timeout-request", "payment-timeout",
                    ),
                )
        self.assertEqual(response.status_code, 502)
        self.assertEqual(Payment.query.count(), 0)
        self.assertEqual(WebhookEvent.query.count(), 0)
        self.assertFalse(can_access_menu(self.restaurant))

    def test_incomplete_or_unexpected_provider_response_is_rejected(self):
        invalid_responses = (
            None,
            [],
            {"id": "different-payment-id", "status": "approved"},
            {"id": "payment-webhook-id", "status": "approved", "currency_id": "BRL"},
            {"id": "payment-webhook-id", "status": "unknown", "currency_id": "BRL",
             "transaction_amount": 19.90},
            {"id": "payment-webhook-id", "status": [], "currency_id": "BRL",
             "transaction_amount": 19.90, "external_reference": "external-webhook-reference"},
            {"id": "payment-webhook-id", "status": "approved", "currency_id": "BRL",
             "transaction_amount": 19.90, "external_reference": {}},
        )
        self.create_authorized_basic_subscription()
        for provider_response in invalid_responses:
            with self.subTest(provider_response=type(provider_response).__name__):
                response = self.post_mocked_payment_webhook(
                    resource_id="payment-webhook-id",
                    provider_response=provider_response,
                    create_subscription=False,
                )
                self.assertEqual(response.status_code, 502)
                self.assertEqual(Payment.query.count(), 0)
                self.assertEqual(WebhookEvent.query.count(), 0)
                self.assertFalse(can_access_menu(self.restaurant))

    def test_invalid_webhook_identification_is_rejected(self):
        timestamp = str(int(datetime.now(timezone.utc).timestamp()))
        with patch.dict(self.app.config, {"MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token"}):
            response = self.client.post(
                "/cobranca/webhook?data.id=payment-valid&type=payment",
                json={"type": "payment", "action": "payment.updated", "data": []},
                headers=self.signed_webhook_headers(
                    timestamp, "invalid-body-request", "payment-valid",
                ),
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(WebhookEvent.query.count(), 0)

        with patch.dict(self.app.config, {"MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token"}):
            response = self.client.post(
                "/cobranca/webhook?data.id=payment-valid",
                json={"data": {"id": "payment-valid"}},
                headers=self.signed_webhook_headers(
                    timestamp, "missing-type-request", "payment-valid",
                ),
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(WebhookEvent.query.count(), 0)

    def test_simultaneous_duplicate_payment_notifications_are_idempotent(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = (Path(temp_dir) / "concurrent-webhook.db").as_posix()
            app = create_app({
                "TESTING": True,
                "SECRET_KEY": "concurrency-webhook-test-secret-123456",
                "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path}",
                "WTF_CSRF_ENABLED": False,
                "MERCADOPAGO_ENVIRONMENT": "sandbox",
                "MERCADOPAGO_SANDBOX_ACCESS_TOKEN": "APP_USR-test-token",
                "MERCADOPAGO_SANDBOX_WEBHOOK_SECRET": "webhook-test-secret",
                "MERCADOPAGO_PRODUCTION_ACCESS_TOKEN": "",
                "MERCADOPAGO_PRODUCTION_WEBHOOK_SECRET": "",
                "SQLALCHEMY_ENGINE_OPTIONS": {"connect_args": {"timeout": 30}},
            })
            with app.app_context():
                db.create_all()
                seed_initial_data(app)
                plan = Plan.query.filter_by(slug="basic").one()
                restaurant = Restaurant(
                    name="Webhook Concorrente", slug="webhook-concorrente",
                    plan_id=plan.id, phone="5511888888888",
                )
                db.session.add(restaurant)
                db.session.flush()
                restaurant.access_override = None
                subscription = Subscription(
                    restaurant_id=restaurant.id, plan_id=plan.id, amount_cents=1990,
                    provider_id="preapproval-concurrent", status="authorized",
                    external_reference="concurrent-webhook-reference",
                )
                db.session.add(subscription)
                db.session.add(User(
                    email="webhook-concurrent@example.test",
                    password="Another-Strong-Password-3",
                    role="restaurant", restaurant_id=restaurant.id,
                ))
                restaurant_id = restaurant.id
                db.session.commit()

            barrier = threading.Barrier(2)
            provider = {
                "id": "payment-concurrent",
                "preapproval_id": "preapproval-concurrent",
                "external_reference": "concurrent-webhook-reference",
                "status": "approved",
                "transaction_amount": 19.90,
                "currency_id": "BRL",
                "date_approved": datetime.now(timezone.utc).isoformat(),
            }

            def wait_for_both_queries(resource, token):
                barrier.wait(timeout=15)
                return provider

            timestamp = str(int(datetime.now(timezone.utc).timestamp()))
            headers = self.signed_webhook_headers(
                timestamp, "concurrent-webhook-request", "payment-concurrent",
            )
            try:
                clients = [app.test_client(), app.test_client()]
                with patch("app.billing.fetch_provider_resource", side_effect=wait_for_both_queries):
                    with ThreadPoolExecutor(max_workers=2) as executor:
                        responses = list(executor.map(
                            lambda client: client.post(
                                "/cobranca/webhook?data.id=payment-concurrent&type=payment",
                                json={"type": "payment", "action": "payment.updated",
                                      "data": {"id": "payment-concurrent"}},
                                headers=headers,
                            ),
                            clients,
                        ))
                self.assertTrue(all(response.status_code == 200 for response in responses))
                with app.app_context():
                    self.assertEqual(Payment.query.count(), 1)
                    self.assertEqual(WebhookEvent.query.count(), 1)
                    self.assertTrue(can_access_menu(db.session.get(Restaurant, restaurant_id)))
            finally:
                with app.app_context():
                    db.session.remove()
                    db.engine.dispose()

    def test_checkout_is_not_available_without_real_access_token(self):
        self.login("manager@example.test", "Correct-Horse-Battery-2")
        response = self.client.post("/cobranca/checkout", data={"plan": "professional"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Subscription.query.count(), 0)


if __name__ == "__main__":
    unittest.main()
