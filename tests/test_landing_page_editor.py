import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from app import create_app
from app.extensions import db
from app.landing_page import DEFAULT_LANDING_PAGE, validate_landing_page
from app.models import LandingPageConfig, User


class LandingPageEditorTestCase(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.tempdir.name) / "landing-test.sqlite"
        self.app = self.make_app()
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        db.session.add_all([
            User(email="landing-admin@example.test", password="Landing-Admin-Password-1", role="superadmin"),
            User(email="landing-manager@example.test", password="Landing-Manager-Password-1", role="restaurant"),
        ])
        db.session.commit()
        self.client = self.app.test_client()

    def make_app(self):
        return create_app({
            "TESTING": True,
            "SECRET_KEY": "landing-editor-tests-secret-key-123456",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{self.database_path.as_posix()}",
            "WTF_CSRF_ENABLED": False,
            "SQLALCHEMY_ENGINE_OPTIONS": {"connect_args": {"timeout": 30}},
        })

    def tearDown(self):
        if self.context is not None:
            db.session.remove()
            db.engine.dispose()
            self.context.pop()
        self.tempdir.cleanup()

    def login(self, email, password):
        return self.client.post("/entrar", data={"email": email, "password": password})

    def test_editor_is_exclusive_to_superadmin(self):
        self.assertEqual(self.client.get("/admin/landing").status_code, 302)
        self.login("landing-manager@example.test", "Landing-Manager-Password-1")
        self.assertEqual(self.client.get("/admin/landing").status_code, 403)
        self.assertEqual(self.client.post("/admin/landing/publicar", json=DEFAULT_LANDING_PAGE).status_code, 403)
        self.client.post("/sair")
        self.login("landing-admin@example.test", "Landing-Admin-Password-1")
        response = self.client.get("/admin/landing")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Editor da landing page", response.data)

    def test_draft_is_private_until_published_and_survives_new_app_instance(self):
        self.login("landing-admin@example.test", "Landing-Admin-Password-1")
        config = copy.deepcopy(DEFAULT_LANDING_PAGE)
        config["sections"][0]["title"] = "Conteúdo personalizado salvo"
        response = self.client.post("/admin/landing/salvar", json=config)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b"Conte\xc3\xbado personalizado salvo", self.client.get("/").data)
        self.assertNotIn(b"Conte\xc3\xbado personalizado salvo", self.client.get("/como-funciona").data)

        response = self.client.post("/admin/landing/publicar", json=config)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Conteúdo personalizado salvo".encode(), self.client.get("/como-funciona").data)
        db.session.remove()
        db.engine.dispose()
        self.context.pop()
        self.context = None

        second_app = self.make_app()
        with second_app.app_context():
            record = db.session.get(LandingPageConfig, 1)
            self.assertEqual(json.loads(record.draft_json)["sections"][0]["title"], "Conteúdo personalizado salvo")
            self.assertEqual(json.loads(record.published_json)["sections"][0]["title"], "Conteúdo personalizado salvo")
            db.session.remove()
            db.engine.dispose()

    def test_cancel_and_reset_change_draft_without_unpublishing_current_page(self):
        self.login("landing-admin@example.test", "Landing-Admin-Password-1")
        published = copy.deepcopy(DEFAULT_LANDING_PAGE)
        published["sections"][0]["title"] = "Publicado e preservado"
        self.assertEqual(self.client.post("/admin/landing/publicar", json=published).status_code, 200)
        draft = copy.deepcopy(published)
        draft["sections"][0]["title"] = "Rascunho descartável"
        self.assertEqual(self.client.post("/admin/landing/salvar", json=draft).status_code, 200)
        cancelled = self.client.post("/admin/landing/cancelar").get_json()
        self.assertEqual(cancelled["config"]["sections"][0]["title"], "Publicado e preservado")
        restored = self.client.post("/admin/landing/restaurar").get_json()
        self.assertEqual(restored["config"], DEFAULT_LANDING_PAGE)
        self.assertIn("Publicado e preservado".encode(), self.client.get("/como-funciona").data)

    def test_invalid_content_and_arbitrary_media_hosts_are_rejected(self):
        bad = copy.deepcopy(DEFAULT_LANDING_PAGE)
        bad["sections"][0]["title"] = "<script>alert(1)</script>"
        # Text is escaped, not executable; unsafe link schemes and video hosts are rejected.
        bad["sections"][0]["button_url"] = "javascript:alert(1)"
        self.login("landing-admin@example.test", "Landing-Admin-Password-1")
        self.assertEqual(self.client.post("/admin/landing/salvar", json=bad).status_code, 400)
        bad = copy.deepcopy(DEFAULT_LANDING_PAGE)
        bad["sections"][3]["video_url"] = "https://attacker-youtube.com/watch?v=abcdefgh"
        with self.assertRaises(ValueError):
            validate_landing_page(bad)

    def test_image_upload_reencodes_supported_image_and_rejects_svg(self):
        self.login("landing-admin@example.test", "Landing-Admin-Password-1")
        image_bytes = io.BytesIO()
        Image.new("RGB", (20, 20), "orange").save(image_bytes, format="PNG")
        response = self.client.post("/admin/landing/imagem", data={
            "image": (io.BytesIO(image_bytes.getvalue()), "food.png"),
        }, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 200)
        image_url = response.get_json()["image_url"]
        self.assertTrue(image_url.startswith("data:image/jpeg;base64,"))
        bad = self.client.post("/admin/landing/imagem", data={
            "image": (io.BytesIO(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"), "art.svg"),
        }, content_type="multipart/form-data")
        self.assertEqual(bad.status_code, 400)
        self.assertIn("imagem", bad.get_json()["error"].lower())


    def test_home_page_uses_published_landing_and_keeps_plans_and_login_access(self):
        self.login("landing-admin@example.test", "Landing-Admin-Password-1")
        config = copy.deepcopy(DEFAULT_LANDING_PAGE)
        config["sections"][0]["title"] = "Landing publicada na p\u00e1gina inicial"
        config["sections"][0]["secondary_label"] = "Ver planos"
        config["sections"][0]["secondary_url"] = "/#planos"
        config["sections"][3]["video_url"] = "https://youtu.be/abcdefgh"
        self.assertEqual(self.client.post("/admin/landing/publicar", json=config).status_code, 200)

        home = self.client.get("/")
        presentation = self.client.get("/como-funciona")
        self.assertEqual(home.status_code, 200)
        self.assertIn("Landing publicada na p\u00e1gina inicial".encode(), home.data)
        self.assertIn(b'id="planos"', home.data)
        self.assertIn(b"Ver planos", home.data)
        self.assertIn(b'href="/entrar"', home.data)
        self.assertIn(b"www.youtube-nocookie.com/embed/abcdefgh", home.data)
        self.assertIn("Landing publicada na p\u00e1gina inicial".encode(), presentation.data)
        self.client.post("/sair")
        self.assertEqual(self.client.get("/entrar").status_code, 200)
        responsive_css = self.client.get("/static/landing-editor.css")
        self.assertEqual(responsive_css.status_code, 200)
        self.assertIn(b"@media", responsive_css.data)

    def test_home_page_falls_back_to_existing_content_without_valid_publication(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("Seu card\u00e1pio digital.".encode(), home.data)
        self.assertIn(b'id="planos"', home.data)

        db.session.add(LandingPageConfig(
            id=1,
            draft_json=json.dumps(DEFAULT_LANDING_PAGE, ensure_ascii=False),
            published_json="{invalid-json",
        ))
        db.session.commit()
        invalid_home = self.client.get("/")
        self.assertEqual(invalid_home.status_code, 200)
        self.assertIn("Seu card\u00e1pio digital.".encode(), invalid_home.data)
        invalid_presentation = self.client.get("/como-funciona")
        self.assertEqual(invalid_presentation.status_code, 200)
        self.assertIn("Apresenta\u00e7\u00e3o comercial".encode(), invalid_presentation.data)



if __name__ == "__main__":
    unittest.main()
