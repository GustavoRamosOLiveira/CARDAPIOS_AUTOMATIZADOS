import importlib.util
import unittest
from datetime import datetime, timezone
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from app import create_app
from app.extensions import db
from app.models import Category, Plan, Product, ProductReview, Restaurant, User
from app.seed import seed_initial_data


MIGRATION_PATH = Path(__file__).parents[1] / "migrations" / "versions" / "c7f2a91d4e60_product_reviews.py"
SPEC = importlib.util.spec_from_file_location("product_reviews_migration", MIGRATION_PATH)
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)


class ProductReviewTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app({
            "TESTING": True,
            "SECRET_KEY": "product-reviews-tests-secret-key-123",
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "WTF_CSRF_ENABLED": False,
        })
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        seed_initial_data(self.app)
        self.restaurant = Restaurant.query.filter_by(slug="restaurante-demo").one()
        self.restaurant.access_override = "free"
        self.category = Category(restaurant_id=self.restaurant.id, name="Lanches")
        db.session.add(self.category)
        db.session.flush()
        self.product = Product(restaurant_id=self.restaurant.id, category_id=self.category.id, name="X-Burger", price_cents=2500)
        db.session.add(self.product)
        self.other = Restaurant(name="Outro Restaurante", slug="outro-review", plan_id=self.restaurant.plan_id, access_override="free")
        db.session.add(self.other)
        db.session.flush()
        self.other_category = Category(restaurant_id=self.other.id, name="Pratos")
        db.session.add(self.other_category)
        db.session.flush()
        self.other_product = Product(restaurant_id=self.other.id, category_id=self.other_category.id, name="Prato", price_cents=3000)
        self.admin = User(email="review-admin@example.test", password="Review-Admin-Password-1", role="superadmin")
        self.manager = User(email="review-manager@example.test", password="Review-Manager-Password-1", role="restaurant", restaurant_id=self.restaurant.id)
        self.other_manager = User(email="review-manager-b@example.test", password="Review-Manager-B-Password-1", role="restaurant", restaurant_id=self.other.id)
        db.session.add_all([self.other_product, self.admin, self.manager, self.other_manager])
        db.session.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        db.engine.dispose()
        self.context.pop()

    def login(self, email, password):
        return self.client.post("/entrar", data={"email": email, "password": password})

    def public_review_url(self, product=None, slug=None):
        product = product or self.product
        slug = slug or self.restaurant.slug
        return f"/api/restaurantes/{slug}/produtos/{product.id}/avaliacoes"

    def make_review(self, product=None, restaurant=None, rating=5, comment="Muito bom", status="pending", token=None):
        product = product or self.product
        restaurant = restaurant or self.restaurant
        review = ProductReview(
            restaurant_id=restaurant.id, product_id=product.id, rating=rating,
            comment=comment, status=status,
            visitor_token_hash=token or ("a" * 63 + str(ProductReview.query.count() % 10)),
            created_at=datetime.now(timezone.utc),
        )
        db.session.add(review)
        db.session.commit()
        return review

    def test_anonymous_rating_is_pending_and_duplicate_submission_is_limited(self):
        self.client.get(f"/{self.restaurant.slug}")
        response = self.client.post(self.public_review_url(), data={"rating": "4", "comment": "Gostei muito"})
        self.assertEqual(response.status_code, 302)
        review = ProductReview.query.one()
        self.assertEqual(review.rating, 4)
        self.assertEqual(review.comment, "Gostei muito")
        self.assertEqual(review.status, "pending")
        self.assertFalse(hasattr(review, "verified"))
        duplicate = self.client.post(self.public_review_url(), data={"rating": "5", "comment": "Outra"})
        self.assertEqual(duplicate.status_code, 302)
        self.assertEqual(ProductReview.query.count(), 1)
        public_page = self.client.get(f"/{self.restaurant.slug}")
        self.assertIn(b"Sem avalia", public_page.data)
        self.assertNotIn(b"Gostei muito", public_page.data)

    def test_rating_comment_and_markup_validation(self):
        self.client.get(f"/{self.restaurant.slug}")
        for payload in (
            {"rating": "0", "comment": "x"},
            {"rating": "6", "comment": "x"},
            {"rating": "2.5", "comment": "x"},
            {"rating": "5", "comment": "x" * 501},
            {"rating": "3", "comment": "<script>alert(1)</script>"},
        ):
            response = self.client.post(self.public_review_url(), json=payload)
            self.assertEqual(response.status_code, 400)
        self.assertEqual(ProductReview.query.count(), 0)

    def test_public_endpoint_enforces_csrf(self):
        self.app.config["WTF_CSRF_ENABLED"] = True
        response = self.client.post(self.public_review_url(), data={"rating": "5", "comment": "Ok"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(ProductReview.query.count(), 0)

    def test_review_cannot_be_assigned_to_another_restaurants_product(self):
        response = self.client.post(self.public_review_url(self.other_product), json={"rating": 5, "comment": "Invasão"})
        self.assertEqual(response.status_code, 404)
        response = self.client.post(self.public_review_url(self.product, self.other.slug), json={"rating": 5, "comment": "Invasão"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(ProductReview.query.count(), 0)

    def test_public_average_uses_only_published_reviews_and_escapes_text(self):
        self.make_review(rating=5, comment="Excelente", status="published")
        self.make_review(rating=3, comment="Bom", status="published")
        self.make_review(rating=1, comment="Pendente", status="pending")
        self.make_review(rating=1, comment="Oculta", status="hidden")
        response = self.client.get(f"/{self.restaurant.slug}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"aria-label=\"M\xc3\xa9dia 4.0 de 5\"", response.data)
        self.assertIn(b"2 avalia", response.data)
        self.assertIn(b"Excelente", response.data)
        self.assertNotIn(b"Pendente", response.data)
        self.assertNotIn(b"Oculta", response.data)
        self.assertIn(b"N\xc3\xa3o s\xc3\xa3o identificadas como verificadas por pedido", response.data)

    def test_template_escapes_stored_comment_even_if_legacy_data_contains_markup(self):
        self.make_review(rating=5, comment="<script>alert(1)</script>", status="published")
        response = self.client.get(f"/{self.restaurant.slug}")
        self.assertIn(b"&lt;script&gt;alert(1)&lt;/script&gt;", response.data)
        self.assertNotIn(b"<script>alert(1)</script>", response.data)

    def test_anonymous_session_rate_limit_caps_many_product_reviews(self):
        products = [self.product]
        products.extend(Product(
            restaurant_id=self.restaurant.id, category_id=self.category.id,
            name=f"Item {number}", price_cents=1000,
        ) for number in range(2, 22))
        db.session.add_all(products[1:])
        db.session.commit()
        self.client.get(f"/{self.restaurant.slug}")
        for product in products[:20]:
            response = self.client.post(self.public_review_url(product), json={"rating": 5, "comment": ""})
            self.assertEqual(response.status_code, 201)
        limited = self.client.post(self.public_review_url(products[20]), json={"rating": 5, "comment": ""})
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(ProductReview.query.count(), 20)

    def test_restaurant_can_moderate_own_reviews_but_not_another_restaurant(self):
        own = self.make_review()
        foreign = self.make_review(self.other_product, self.other)
        self.login(self.manager.email, "Review-Manager-Password-1")
        self.assertEqual(self.client.get("/painel/avaliacoes").status_code, 200)
        response = self.client.post(f"/painel/avaliacoes/{own.id}/moderacao", data={"status": "published"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.session.get(ProductReview, own.id).status, "published")
        response = self.client.post(f"/painel/avaliacoes/{foreign.id}/moderacao", data={"status": "hidden"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(db.session.get(ProductReview, foreign.id).status, "pending")
        self.assertEqual(db.session.query(ProductReview).filter_by(restaurant_id=self.restaurant.id, status="published").count(), 1)
        self.assertEqual(db.session.query(ProductReview).filter_by(restaurant_id=self.other.id, status="pending").count(), 1)

    def test_review_panel_permissions_and_filters(self):
        self.assertEqual(self.client.get("/painel/avaliacoes").status_code, 302)
        self.login(self.manager.email, "Review-Manager-Password-1")
        self.make_review(rating=2)
        self.make_review(rating=5)
        filtered = self.client.get("/painel/avaliacoes?status=pending&rating=2")
        self.assertEqual(filtered.status_code, 200)
        self.assertIn(b"Nota 2/5", filtered.data)
        self.assertNotIn(b"Nota 5/5", filtered.data)
        self.client.post("/sair")
        self.login(self.admin.email, "Review-Admin-Password-1")
        self.assertEqual(self.client.get("/painel/avaliacoes").status_code, 403)
        admin_view = self.client.get("/admin/avaliacoes")
        self.assertEqual(admin_view.status_code, 200)
        self.assertIn(self.restaurant.name.encode(), admin_view.data)
        self.assertNotIn(self.manager.email.encode(), admin_view.data)

    def test_hidden_review_is_removed_from_average_after_reactivation_cycle(self):
        review = self.make_review(rating=5, status="published")
        self.login(self.manager.email, "Review-Manager-Password-1")
        self.client.post(f"/painel/avaliacoes/{review.id}/moderacao", data={"status": "hidden"})
        page = self.client.get(f"/{self.restaurant.slug}")
        self.assertIn(b"Sem avalia", page.data)
        self.client.post(f"/painel/avaliacoes/{review.id}/moderacao", data={"status": "published"})
        page = self.client.get(f"/{self.restaurant.slug}")
        self.assertIn(b"M\xc3\xa9dia 5.0 de 5", page.data)


class ProductReviewMigrationTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        with self.engine.begin() as connection:
            connection.execute(text("CREATE TABLE restaurant (id INTEGER PRIMARY KEY)"))
            connection.execute(text("CREATE TABLE user (id INTEGER PRIMARY KEY)"))
            connection.execute(text("CREATE TABLE product (id INTEGER PRIMARY KEY, restaurant_id INTEGER NOT NULL, UNIQUE (restaurant_id, id))"))
            connection.execute(text("INSERT INTO restaurant VALUES (1)"))
            connection.execute(text("INSERT INTO user VALUES (1)"))
            connection.execute(text("INSERT INTO product VALUES (1, 1)"))
    def tearDown(self):
        self.engine.dispose()
    def _run(self, fn):
        with self.engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                fn()
    def test_upgrade_downgrade_preserves_preexisting_records(self):
        self._run(MIGRATION.upgrade)
        self.assertIn("product_review", inspect(self.engine).get_table_names())
        with self.engine.begin() as connection:
            connection.execute(text("INSERT INTO product_review (restaurant_id, product_id, rating, comment, status, visitor_token_hash, created_at) VALUES (1, 1, 5, 'Ótimo', 'pending', :token, '2026-01-01')"), {"token": "a" * 64})
        self._run(MIGRATION.downgrade)
        self.assertNotIn("product_review", inspect(self.engine).get_table_names())
        with self.engine.connect() as connection:
            self.assertEqual(connection.execute(text("SELECT COUNT(*) FROM restaurant")).scalar_one(), 1)
            self.assertEqual(connection.execute(text("SELECT COUNT(*) FROM product")).scalar_one(), 1)

    def test_review_model_ddl_compiles_for_postgresql(self):
        ddl = str(CreateTable(ProductReview.__table__).compile(dialect=postgresql.dialect()))
        self.assertIn("CREATE TABLE product_review", ddl)
        self.assertIn("FOREIGN KEY(restaurant_id, product_id)", ddl)
        self.assertIn("rating BETWEEN 1 AND 5", ddl)


if __name__ == "__main__":
    unittest.main()
