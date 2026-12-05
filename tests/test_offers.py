import json
import unittest
import uuid
import tempfile
import threading
from pathlib import Path
from datetime import datetime, timedelta, timezone

from app import create_app
from app.extensions import db
from app.models import Category, Coupon, Plan, Product, Promotion, PromotionBanner, Restaurant, User
from app.seed import seed_initial_data
from app.menu import reserve_coupon_usage


class OffersTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        database_path = Path(self.tempdir.name) / "offers.sqlite"
        self.app = create_app({"TESTING": True, "SECRET_KEY": "offers-test-key-long-enough-123456", "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path.as_posix()}", "WTF_CSRF_ENABLED": False})
        self.ctx = self.app.app_context(); self.ctx.push(); db.create_all(); seed_initial_data(self.app)
        self.restaurant = Restaurant.query.filter_by(slug="restaurante-demo").one()
        self.restaurant.plan.features_json = json.dumps({"coupons": True, "banners": True, "pickup": True})
        self.restaurant.phone = "5511999999999"
        self.category = Category(restaurant_id=self.restaurant.id, name="Lanches")
        db.session.add(self.category); db.session.flush()
        self.product = Product(restaurant_id=self.restaurant.id, category_id=self.category.id, name="Hamburguer", price_cents=2000)
        db.session.add(self.product)
        self.user = User(email="offers@example.test", password="Offers-Strong-Password-1", role="restaurant", restaurant_id=self.restaurant.id)
        db.session.add(self.user); db.session.commit(); self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove(); db.drop_all(); db.engine.dispose(); self.ctx.pop(); self.tempdir.cleanup()

    def _quote(self, **extra):
        data = {"fulfillment": "pickup", "items": [{"product_id": self.product.id, "quantity": 1}], **extra}
        return self.client.post(f"/api/restaurantes/{self.restaurant.slug}/cotacao", json=data)

    def test_percent_and_fixed_coupons_are_server_calculated_and_usage_reserved_only_on_order(self):
        c = Coupon(restaurant_id=self.restaurant.id, code="BEMVINDO", name="Bem vindo", discount_percent=10, discount_type="percent", discount_value=10)
        db.session.add(c); db.session.commit()
        quote = self._quote(coupon_code="bemvindo")
        self.assertEqual(quote.status_code, 200); self.assertEqual(quote.json["discount_cents"], 200)
        self.assertEqual(c.uses_count, 0)
        c.discount_type, c.discount_value = "fixed", 500; db.session.commit()
        self.assertEqual(self._quote(coupon_code="BEMVINDO").json["discount_cents"], 500)
        payload = {"idempotency_key": str(uuid.uuid4()), "customer_name": "Cliente", "customer_phone": "11987654321", "fulfillment": "pickup", "payment_method": "Pix", "items": [{"product_id": self.product.id, "quantity": 1}], "coupon_code": "BEMVINDO"}
        response = self.client.post(f"/api/restaurantes/{self.restaurant.slug}/pedidos", json=payload)
        self.assertEqual(response.status_code, 200); self.assertEqual(c.uses_count, 1)

    def test_minimum_target_limit_and_atomic_reservation(self):
        c = Coupon(restaurant_id=self.restaurant.id, code="ALVO", discount_percent=10, discount_type="percent", discount_value=10, minimum_order_cents=2100, eligible_product_ids=json.dumps([self.product.id]), max_uses=1)
        db.session.add(c); db.session.commit()
        self.assertEqual(self._quote(coupon_code="ALVO").status_code, 400)
        c.minimum_order_cents = 0; db.session.commit()
        self.assertEqual(self._quote(coupon_code="ALVO").status_code, 200)
        payload = {"idempotency_key": str(uuid.uuid4()), "customer_name": "Cliente", "customer_phone": "11987654321", "fulfillment": "pickup", "payment_method": "Pix", "items": [{"product_id": self.product.id, "quantity": 1}], "coupon_code": "ALVO"}
        self.assertEqual(self.client.post(f"/api/restaurantes/{self.restaurant.slug}/pedidos", json=payload).status_code, 200)
        self.assertEqual(self._quote(coupon_code="ALVO").status_code, 400)

    def test_concurrent_reservations_cannot_exceed_coupon_limit(self):
        coupon = Coupon(restaurant_id=self.restaurant.id, code="ULTIMO", discount_percent=10, max_uses=1)
        db.session.add(coupon); db.session.commit()
        coupon_id, restaurant_id = coupon.id, self.restaurant.id
        barrier = threading.Barrier(2)
        results = []
        def reserve():
            with self.app.app_context():
                try:
                    barrier.wait(timeout=5)
                    results.append(reserve_coupon_usage(coupon_id, restaurant_id))
                    db.session.commit()
                except Exception as error:
                    db.session.rollback()
                    results.append(error)
                finally:
                    db.session.remove()
        workers = [threading.Thread(target=reserve) for _ in range(2)]
        for worker in workers: worker.start()
        for worker in workers: worker.join(timeout=10)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(sorted(results, key=str), [False, True])
        db.session.expire_all()
        self.assertEqual(Coupon.query.get(coupon.id).uses_count, 1)

    def test_promotion_applies_to_quote_and_banner_is_public_only_when_active(self):
        now = datetime.now(timezone.utc)
        db.session.add(Promotion(restaurant_id=self.restaurant.id, name="Oferta", product_id=self.product.id, discount_type="percent", discount_value=25, starts_at=now-timedelta(minutes=1), ends_at=now+timedelta(hours=1)))
        db.session.add(PromotionBanner(restaurant_id=self.restaurant.id, title="Promo", image_url="https://images.example.test/promo.png", action_url="/categoria", is_active=True))
        db.session.add(PromotionBanner(restaurant_id=self.restaurant.id, title="Oculto", image_url="https://images.example.test/off.png", is_active=False))
        db.session.commit()
        self.assertEqual(self._quote().json["subtotal_cents"], 1500)
        page = self.client.get(f"/{self.restaurant.slug}")
        self.assertIn(b"Promo", page.data); self.assertNotIn(b"Oculto", page.data)
        self.assertIn(b"25", page.data)

    def test_coupon_edit_duplicate_and_cancel_releases_reserved_use(self):
        c = Coupon(restaurant_id=self.restaurant.id, code="ORIGINAL", discount_percent=10, discount_type="percent", discount_value=10, max_uses=2)
        other = Coupon(restaurant_id=self.restaurant.id, code="OUTRO", discount_percent=5)
        db.session.add_all([c, other]); db.session.commit()
        self.client.post("/entrar", data={"email": self.user.email, "password": "Offers-Strong-Password-1"})
        duplicate = self.client.post(f"/painel/cupons/{c.id}/editar", data={"code":"outro", "discount_type":"percent", "discount_value":"10", "minimum_order":"0"})
        self.assertEqual(duplicate.status_code, 400)
        payload = {"idempotency_key": str(uuid.uuid4()), "customer_name": "Cliente", "customer_phone": "11987654321", "fulfillment": "pickup", "payment_method": "Pix", "items": [{"product_id": self.product.id, "quantity": 1}], "coupon_code": "ORIGINAL"}
        self.assertEqual(self.client.post(f"/api/restaurantes/{self.restaurant.slug}/pedidos", json=payload).status_code, 200)
        order = self.restaurant.orders[-1]
        self.assertEqual(c.uses_count, 1)
        self.client.post(f"/painel/pedidos/{order.id}/status", data={"status":"Cancelado"})
        self.assertEqual(c.uses_count, 0)
        self.assertFalse(order.coupon_use_reserved)

    def test_tenant_scoping_and_secure_banner_fields(self):
        other = Restaurant(name="Outro", slug="outro", plan_id=self.restaurant.plan_id, access_override="free")
        db.session.add(other); db.session.flush()
        foreign = Coupon(restaurant_id=other.id, code="PRIVADO", discount_percent=10)
        db.session.add(foreign); db.session.commit()
        self.assertEqual(self._quote(coupon_code="PRIVADO").status_code, 400)
        self.client.post("/entrar", data={"email": self.user.email, "password": "Offers-Strong-Password-1"})
        self.assertEqual(self.client.post("/painel/banners", data={"title":"X", "image_url":"javascript:alert(1)"}).status_code, 400)
        self.assertEqual(self.client.get("/painel/promocoes").status_code, 200)


if __name__ == "__main__": unittest.main()
