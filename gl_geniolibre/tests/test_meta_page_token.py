# -*- coding: utf-8 -*-
"""El token de página sale solo del usuario del sistema de Meta."""
from unittest.mock import patch
from urllib.parse import urlsplit

import requests

from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools import mute_logger

from .test_project_marketing_flow import FakeResponse

LOGGER = "odoo.addons.gl_geniolibre.models.res_partner"
IG = {"instagram_business_account": {"id": "ig-1"}}


@tagged("post_install", "-at_install")
class TestMetaPageToken(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.icp = cls.env["ir.config_parameter"].sudo()
        cls.icp.set_str("gl_facebook.api_version", "v26.0")
        cls.icp.set_str("gl_facebook.api_key", "PERSONAL-TOKEN")
        cls.icp.set_str("gl_facebook.meta_system_user_access_token", "SYS-TOKEN")
        cls.icp.set_str("gl_facebook.meta_system_user_token_expires_at", "")
        cls.partner = cls.env["res.partner"].create({
            "name": "Cliente página", "facebook_page_id": "123", "facebook_page_access_token": "OLD",
        })

    def setUp(self):
        super().setUp()
        self.accounts = []      # páginas que ve el usuario del sistema
        self.pages = {}         # respuesta directa por página
        self.down = False
        self.tokens = set()
        self.startPatcher(patch("requests.request", self._request))
        self.startPatcher(patch("requests.get", lambda url, **kw: self._request("GET", url, **kw)))

    def _request(self, method, url, params=None, **kw):
        self.tokens.add((params or {}).get("access_token"))
        if self.down:
            raise requests.exceptions.ConnectionError(f"fallo en {url}?access_token=SYS-TOKEN")
        path = urlsplit(url).path.split("/", 2)[-1]
        if path == "me/adaccounts":
            return FakeResponse({"data": []})
        if path == "me/accounts":
            return FakeResponse({"data": self.accounts})
        if path in self.pages:
            return FakeResponse(self.pages[path])
        return FakeResponse({"error": {"message": "Unsupported get request", "code": 100}}, 400)

    def _page(self, tasks=("ANALYZE", "CREATE_CONTENT"), page_id="123", token="PAGE-SYS"):
        return {"id": page_id, "access_token": token, "tasks": list(tasks), **IG}

    def test_button_uses_only_system_token(self):
        self.accounts = [self._page(page_id="999", token="OTRA"), self._page()]
        self.partner.facebook_obtener_datos()
        self.assertEqual(self.partner.facebook_page_access_token, "PAGE-SYS")
        self.assertEqual(self.partner.instagram_page_id, "ig-1")
        self.assertTrue(self.partner.facebook_page_token_renewed_at)
        self.assertEqual(self.tokens, {"SYS-TOKEN"})

    def test_falls_back_to_direct_page_request(self):
        self.pages["123"] = {"id": "123", "access_token": "PAGE-DIRECT"}
        self.partner.facebook_obtener_datos()
        self.assertEqual(self.partner.facebook_page_access_token, "PAGE-DIRECT")
        self.assertEqual(self.tokens, {"SYS-TOKEN"})

    def test_lost_instagram_is_reported(self):
        self.accounts = [self._page()]
        self.partner.facebook_obtener_datos()
        self.assertFalse(self.partner.facebook_page_token_error)
        self.accounts = [{"id": "123", "access_token": "PAGE-2", "tasks": ["ANALYZE", "CREATE_CONTENT"]}]
        self.partner.facebook_obtener_datos()
        self.assertEqual(self.partner.facebook_page_access_token, "PAGE-2", "Facebook sigue funcionando")
        self.assertIn("Instagram", self.partner.facebook_page_token_error)
        self.accounts = [self._page()]
        self.partner.facebook_obtener_datos()
        self.assertFalse(self.partner.facebook_page_token_error)

    def _assert_fails(self, text):
        with self.assertRaises(ValidationError) as error:
            self.partner.facebook_obtener_datos()
        self.assertIn(text, str(error.exception))
        self.assertNotIn("SYS-TOKEN", str(error.exception))
        self.assertEqual(self.partner.facebook_page_access_token, "OLD")
        self.assertNotIn("PERSONAL-TOKEN", self.tokens)

    def test_no_access_warns_and_keeps_old_token(self):
        self._assert_fails("no tiene acceso a la página 123")
        self.pages["123"] = {"id": "123"}  # Meta responde, pero sin token
        self._assert_fails("no tiene acceso a la página 123")

    def test_missing_task_keeps_old_token(self):
        self.accounts = [self._page(tasks=["ANALYZE"])]
        self._assert_fails("permiso de contenido")
        self.accounts = [self._page(tasks=["PROFILE_PLUS_CREATE_CONTENT"])]
        self._assert_fails("permiso de estadísticas")

    @mute_logger(LOGGER)
    def test_network_error_hides_token(self):
        self.down = True
        self._assert_fails("No se pudo conectar con Meta")

    @mute_logger(LOGGER)
    def test_missing_system_token(self):
        self.icp.set_str("gl_facebook.meta_system_user_access_token", "")
        self._assert_fails("System User")

    @mute_logger(LOGGER)
    def test_cron_renews_only_migrated_clients(self):
        migrated, broken = self.env["res.partner"].create([
            {"name": name, "facebook_page_id": page, "facebook_page_access_token": "OLD",
             "facebook_page_token_renewed_at": "2026-01-01 00:00:00"}
            for name, page in (("Migrado", "456"), ("Sin acceso", "789"))
        ])
        self.accounts = [self._page(), self._page(page_id="456", token="NEW")]
        self.env["res.partner"]._cron_refresh_meta_page_tokens()
        self.assertEqual(self.partner.facebook_page_access_token, "OLD", "Sin migrar: no se toca")
        self.assertEqual(migrated.facebook_page_access_token, "NEW")
        self.assertFalse(migrated.facebook_page_token_error)
        self.assertEqual(broken.facebook_page_access_token, "OLD")
        self.assertIn("no tiene acceso", broken.facebook_page_token_error)
