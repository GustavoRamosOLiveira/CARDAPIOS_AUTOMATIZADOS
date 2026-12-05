import json
import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from app import create_app
from app.extensions import db
from app.models import Plan, Restaurant, User
from app.qr_codes import (
    build_menu_qr_url,
    make_qr_code,
    normalize_table_labels,
    render_qr_pdf,
)


class RestaurantQrCodeTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        database_path = Path(self.tempdir.name) / "qr-test.sqlite"
        self.app = create_app({
            "TESTING": True,
            "SECRET_KEY": "qr-code-tests-secret-key-1234567890",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path.as_posix()}",
            "APP_BASE_URL": "https://menus.example.test",
            "WTF_CSRF_ENABLED": False,
        })
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        plan = Plan(
            slug="professional", name="Profissional", price_cents=4900,
            features_json=json.dumps({"qr_code": True}),
        )
        no_qr_plan = Plan(
            slug="basic", name="Básico", price_cents=1900,
            features_json=json.dumps({"qr_code": False}),
        )
        db.session.add_all([plan, no_qr_plan])
        db.session.flush()
        self.restaurant = Restaurant(
            name="Restaurante A", slug="restaurante-a", plan_id=plan.id,
            access_override="free",
        )
        self.other_restaurant = Restaurant(
            name="Restaurante B", slug="restaurante-b", plan_id=plan.id,
            access_override="free",
        )
        self.no_qr_restaurant = Restaurant(
            name="Restaurante Básico", slug="restaurante-basico", plan_id=no_qr_plan.id,
            access_override="free",
        )
        db.session.add_all([self.restaurant, self.other_restaurant, self.no_qr_restaurant])
        db.session.flush()
        db.session.add_all([
            User(email="qr-a@example.test", password="Qr-Account-Password-1", role="restaurant", restaurant_id=self.restaurant.id),
            User(email="qr-b@example.test", password="Qr-Account-Password-2", role="restaurant", restaurant_id=self.other_restaurant.id),
            User(email="qr-basic@example.test", password="Qr-Account-Password-3", role="restaurant", restaurant_id=self.no_qr_restaurant.id),
        ])
        db.session.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.engine.dispose()
        self.context.pop()
        self.tempdir.cleanup()

    def login(self, email, password):
        return self.client.post("/entrar", data={"email": email, "password": password})

    def test_qr_url_encodes_restaurant_and_table_and_creates_readable_matrix(self):
        url = build_menu_qr_url(
            "https://menus.example.test/", "restaurante-a", "Mesa 01",
        )
        self.assertEqual(
            url, "https://menus.example.test/restaurante-a?mesa=Mesa+01",
        )
        qr = make_qr_code(url)
        matrix = qr.get_matrix()
        self.assertEqual(qr.data_list[0].data, url.encode())
        self.assertGreater(len(matrix), 21)
        self.assertEqual(len(matrix), len(matrix[0]))

    def test_qr_page_png_download_and_missing_logo(self):
        self.login("qr-a@example.test", "Qr-Account-Password-1")
        dashboard = self.client.get("/painel/")
        self.assertIn(b"QR Code", dashboard.data)
        page = self.client.get("/painel/qrcode")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Restaurante A", page.data)
        self.assertIn(b"QR Codes por mesa", page.data)
        self.assertNotIn(b"Logo de Restaurante A", page.data)

        response = self.client.get("/painel/qrcode.png")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        self.assertTrue(response.data.startswith(b"\x89PNG\r\n\x1a\n"))
        image = Image.open(io.BytesIO(response.data))
        self.assertGreaterEqual(image.width, 700)
        self.assertFalse(response.headers.get("Content-Disposition", "").startswith("attachment"))

    def test_table_codes_show_identity_and_can_download_png_and_pdf(self):
        self.login("qr-a@example.test", "Qr-Account-Password-1")
        form = {"tables": "Mesa 01\nVaranda"}
        preview = self.client.post("/painel/qrcode", data=form)
        self.assertEqual(preview.status_code, 200)
        self.assertIn(b"Mesa 01", preview.data)
        self.assertIn(b"Varanda", preview.data)
        self.assertIn(b"mesa=Mesa+01", preview.data)

        png = self.client.get("/painel/qrcode.png?mesa=Mesa+01")
        self.assertEqual(png.status_code, 200)
        self.assertTrue(png.data.startswith(b"\x89PNG\r\n\x1a\n"))

        pdf = self.client.post("/painel/qrcode.pdf", data=form)
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf.mimetype, "application/pdf")
        self.assertTrue(pdf.data.startswith(b"%PDF-1.4"))
        self.assertIn(b"Mesa: Mesa 01", pdf.data)
        self.assertIn(b"Restaurante A", pdf.data)
        self.assertIn(b"%%EOF", pdf.data)
        xref_offset = int(pdf.data.rsplit(b"startxref\n", 1)[1].splitlines()[0])
        self.assertEqual(pdf.data[xref_offset:xref_offset + 4], b"xref")

    def test_pdf_paginates_large_table_batches(self):
        labels = [f"Mesa {index:02d}" for index in range(1, 8)]
        codes = [
            (label, build_menu_qr_url("https://menus.example.test", "restaurante-a", label))
            for label in labels
        ]
        pdf = render_qr_pdf(
            codes, "Restaurante A", "https://menus.example.test", "restaurante-a",
        )
        self.assertIn(b"/Count 2", pdf)
        self.assertIn(b"Mesa: Mesa 07", pdf)

    def test_tenant_cannot_choose_another_restaurant_and_unauthenticated_users_are_blocked(self):
        self.assertEqual(self.client.get("/painel/qrcode").status_code, 302)
        self.login("qr-a@example.test", "Qr-Account-Password-1")
        forged = self.client.post("/painel/qrcode", data={
            "restaurant_id": str(self.other_restaurant.id),
            "slug": self.other_restaurant.slug,
            "tables": "Mesa 03",
        })
        self.assertEqual(forged.status_code, 200)
        self.assertIn(b"Restaurante A", forged.data)
        self.assertNotIn(b"restaurante-b", forged.data)
        self.assertIn(b"https://menus.example.test/restaurante-a?mesa=Mesa%2003", forged.data)

        forged_pdf = self.client.post("/painel/qrcode.pdf", data={
            "restaurant_id": str(self.other_restaurant.id),
            "slug": self.other_restaurant.slug,
            "tables": "Mesa 03",
        })
        self.assertEqual(forged_pdf.status_code, 200)
        self.assertIn(b"Restaurante A", forged_pdf.data)
        self.assertNotIn(b"Restaurante B", forged_pdf.data)

        self.client.post("/sair")
        self.assertEqual(self.client.get("/painel/qrcode.png").status_code, 302)

    def test_invalid_table_labels_duplicates_and_plan_gate_are_rejected(self):
        self.login("qr-a@example.test", "Qr-Account-Password-1")
        invalid = self.client.get("/painel/qrcode.png?mesa=%2Foutro-restaurante")
        self.assertEqual(invalid.status_code, 400)
        duplicate = self.client.post("/painel/qrcode.pdf", data={
            "tables": "Mesa 01\nmesa 01",
        })
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(
            normalize_table_labels(["Mesa 01", "Varanda"]),
            ["Mesa 01", "Varanda"],
        )
        with self.assertRaises(ValueError):
            normalize_table_labels(["mesa?redirect=outro"])

        self.client.post("/sair")
        self.login("qr-basic@example.test", "Qr-Account-Password-3")
        self.assertEqual(self.client.get("/painel/qrcode").status_code, 403)

    def test_saved_logo_is_rendered_in_the_interface(self):
        self.restaurant.theme_json = json.dumps({
            "logo_url": "https://images.example.test/restaurant-logo.png",
        })
        db.session.commit()
        self.login("qr-a@example.test", "Qr-Account-Password-1")
        page = self.client.get("/painel/qrcode")
        self.assertIn(b"https://images.example.test/restaurant-logo.png", page.data)

    def test_helpers_and_app_configuration_work_with_sqlite_and_postgresql_dialects(self):
        self.assertTrue(build_menu_qr_url(
            "https://menus.example.test", "restaurant", "01",
        ).endswith("?mesa=01"))
        postgres_app = create_app({
            "TESTING": True,
            "SECRET_KEY": "qr-code-tests-secret-key-1234567890",
            "SQLALCHEMY_DATABASE_URI": "postgresql+psycopg://user:password@localhost/qr_test",
        })
        with postgres_app.app_context():
            self.assertEqual(db.engine.dialect.name, "postgresql")
            db.engine.dispose()
        self.assertEqual(db.engine.dialect.name, "sqlite")


if __name__ == "__main__":
    unittest.main()
