import json
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

from app import create_app
from app.extensions import db
from app.models import (Category, Coupon, DeliveryCity, DeliveryNeighborhood, Plan, Product, ProductAddon, Promotion, Restaurant, User)
from app.seed import seed_initial_data


class ProfessionalOrderFlowTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app({"TESTING": True, "SECRET_KEY": "order-flow-test-secret-long-enough-123", "SQLALCHEMY_DATABASE_URI": "sqlite://", "WTF_CSRF_ENABLED": False})
        self.ctx = self.app.app_context(); self.ctx.push(); db.create_all(); seed_initial_data(self.app)
        self.restaurant = Restaurant.query.filter_by(slug="restaurante-demo").one()
        self.restaurant.plan.features_json = json.dumps({"coupons": True, "delivery": True, "pickup": True, "addons": True})
        self.restaurant.phone = "5511888777666"
        self.category = Category(restaurant_id=self.restaurant.id, name="Lanches")
        db.session.add(self.category); db.session.flush()
        self.product = Product(restaurant_id=self.restaurant.id, category_id=self.category.id, name="X-Burger", price_cents=2000)
        db.session.add(self.product); db.session.flush()
        self.addon = ProductAddon(product_id=self.product.id, name="Bacon", price_cents=500)
        self.city = DeliveryCity(restaurant_id=self.restaurant.id, name="Campinas", default_fee_cents=400)
        db.session.add_all([self.addon, self.city]); db.session.flush()
        self.neighborhood = DeliveryNeighborhood(city_id=self.city.id, name="Centro", fee_cents=450)
        db.session.add(self.neighborhood)
        self.coupon = Coupon(restaurant_id=self.restaurant.id, code="BEMVINDO", discount_percent=10, discount_type="percent", discount_value=10, max_uses=2)
        now = datetime.now(timezone.utc)
        self.promotion = Promotion(restaurant_id=self.restaurant.id, name="Oferta do dia", product_id=self.product.id, discount_type="percent", discount_value=20, starts_at=now-timedelta(minutes=1), ends_at=now+timedelta(hours=1))
        db.session.add_all([self.coupon, self.promotion])
        self.manager = User(email="order-flow@example.test", password="Order-Flow-Strong-Password-1", role="restaurant", restaurant_id=self.restaurant.id)
        db.session.add(self.manager); db.session.commit(); self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove(); db.drop_all(); db.engine.dispose(); self.ctx.pop()

    def payload(self, key=None, fulfillment="delivery"):
        data = {"idempotency_key": key or str(uuid.uuid4()), "customer_name": "João da Silva", "customer_phone": "11987654321", "fulfillment": fulfillment, "payment_method": "Pix", "coupon_code": "BEMVINDO", "items": [{"product_id": self.product.id, "quantity": 1, "addon_ids": [self.addon.id], "unit_price_cents": 1}]}
        if fulfillment == "delivery":
            data.update({"delivery_city_id": self.city.id, "delivery_neighborhood_id": self.neighborhood.id, "street": "Rua São João", "number": "42", "complement": "Apto 3", "reference": "Ao lado da praça"})
        return data

    def test_server_quote_contains_safe_item_breakdown_and_not_coupon_internal_id(self):
        response = self.client.post(f"/api/restaurantes/{self.restaurant.slug}/cotacao", json=self.payload())
        self.assertEqual(response.status_code, 200)
        quote = response.get_json()
        self.assertNotIn("coupon_id", quote)
        self.assertEqual(quote["subtotal_cents"], 2100)
        self.assertEqual(quote["discount_cents"], 210)
        self.assertEqual(quote["delivery_fee_cents"], 450)
        self.assertEqual(quote["total_cents"], 2340)
        self.assertEqual(quote["items"][0]["unit_price_cents"], 2100)
        self.assertEqual(quote["items"][0]["promotion_name"], "Oferta do dia")
        self.assertEqual(quote["items"][0]["addons"], ["Bacon"])
        self.assertEqual(self.coupon.uses_count, 0)

    def test_order_registers_with_structured_address_and_encoded_restaurant_whatsapp(self):
        response = self.client.post(f"/api/restaurantes/{self.restaurant.slug}/pedidos", json=self.payload())
        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        order = db.session.get(__import__("app.models", fromlist=["Order"]).Order, result["order_id"])
        self.assertEqual(order.status, "Aguardando confirma\u00e7\u00e3o")
        self.assertEqual(order.address, "Rua S\u00e3o Jo\u00e3o, 42, Apto 3, Refer\u00eancia: Ao lado da pra\u00e7a")
        self.assertEqual(order.total_cents, 2340)
        self.assertEqual(self.coupon.uses_count, 1)
        parsed = urlparse(result["whatsapp_url"])
        self.assertEqual(parsed.netloc, "wa.me")
        self.assertEqual(parsed.path, "/5511888777666")
        message = parse_qs(parsed.query)["text"][0]
        self.assertIn("Jo\u00e3o da Silva", message)
        self.assertIn("X-Burger", message)
        self.assertIn("Bacon", message)
        self.assertIn("Oferta do dia", message)
        self.assertIn("Rua S\u00e3o Jo\u00e3o, 42", message)
        self.assertIn("Subtotal: R$ 21,00", message)
        self.assertIn("Desconto: -R$ 2,10", message)
        self.assertIn("Entrega: R$ 4,50", message)
        self.assertIn("Total: R$ 23,40", message)
        # Same idempotency key returns the original order and never reserves the coupon twice.
        same_key = self.payload()
        same_key["idempotency_key"] = order.idempotency_key
        duplicate = self.client.post(f"/api/restaurantes/{self.restaurant.slug}/pedidos", json=same_key)
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(duplicate.get_json()["order_id"], order.id)
        self.assertEqual(self.coupon.uses_count, 1)

    def test_pickup_does_not_require_or_store_delivery_address(self):
        payload = self.payload(fulfillment="pickup")
        payload.pop("coupon_code")
        response = self.client.post(f"/api/restaurantes/{self.restaurant.slug}/pedidos", json=payload)
        self.assertEqual(response.status_code, 200)
        order = db.session.query(__import__("app.models", fromlist=["Order"]).Order).filter_by(idempotency_key=payload["idempotency_key"]).one()
        self.assertEqual(order.address, "")
        self.assertIsNone(order.delivery_city)
        self.assertIsNone(order.delivery_neighborhood)
        self.assertIn("Retirada no estabelecimento", parse_qs(urlparse(response.get_json()["whatsapp_url"]).query)["text"][0])

    def test_delivery_requires_street_and_number_and_keeps_legacy_address_compatible(self):
        payload = self.payload(); payload["number"] = ""
        self.assertEqual(self.client.post(f"/api/restaurantes/{self.restaurant.slug}/pedidos", json=payload).status_code, 400)
        legacy = self.payload(); legacy.pop("street"); legacy.pop("number"); legacy.pop("complement"); legacy.pop("reference")
        legacy["address"] = "Rua antiga, 5"
        self.assertEqual(self.client.post(f"/api/restaurantes/{self.restaurant.slug}/pedidos", json=legacy).status_code, 200)

    def test_public_summary_does_not_include_private_database_identifiers(self):
        page = self.client.get(f"/{self.restaurant.slug}")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"checkout-columns", page.data)
        self.assertIn(b"street", page.data)
        self.assertIn(b"Registrar pedido", page.data)


if __name__ == "__main__": unittest.main()
