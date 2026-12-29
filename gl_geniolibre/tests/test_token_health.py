# -*- coding: utf-8 -*-
"""Revisión nocturna de tokens: LinkedIn se renueva si se puede y los problemas se avisan sin repetir."""
import time
from datetime import timedelta
from unittest.mock import patch

import requests
from freezegun import freeze_time

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user
from odoo.tools import mute_logger

from .test_project_marketing_flow import FakeResponse

LOGGER = "odoo.addons.gl_geniolibre.models.gl_token_health"
DAY = 86400


@tagged("post_install", "-at_install")
class TestTokenHealth(TransactionCase):

    def setUp(self):
        super().setUp()
        self.icp = self.env["ir.config_parameter"].sudo()
        self.Health = self.env["gl.token.health"]
        for key in ("gl_facebook.meta_system_user_access_token", "gl_google.refresh_token", "linkedin.refresh_token"):
            self.icp.set_str(key, "")
        self.env["res.partner"].sudo().search([]).write({"facebook_page_id": False, "tiktok_access_token": False})
        self.env.ref("base.user_admin").partner_id.email = "admin@example.com"
        self.icp.set_str("linkedin.access_token", "LI-OLD")
        self.left = 40 * DAY
        self.renewal = FakeResponse({"access_token": "LI-NEW", "expires_in": 60 * DAY})
        self.google = FakeResponse({"access_token": "G"})
        self.sent = []
        self.startPatcher(patch("requests.post", self._post))
        self.startPatcher(patch.object(
            type(self.Health), "_send_alert", lambda _self, problems: self.sent.append(problems) or True))

    def _post(self, url, data=None, timeout=None, **kw):
        self.assertTrue(timeout)
        if url.endswith("introspectToken"):
            if self.left is None:
                raise requests.exceptions.ConnectionError("sin internet")
            return FakeResponse({"active": self.left > 0, "expires_at": int(time.time()) + self.left})
        if "googleapis" in url:
            return self.google
        self.assertEqual(data["refresh_token"], "R")
        return self.renewal

    def _linkedin(self):
        return next(item for item in self.Health._check_all() if item["name"] == "LinkedIn")

    def test_linkedin_far_from_expiring(self):
        item = self._linkedin()
        self.assertTrue(item["ok"])
        self.assertIn("te aviso antes", item["text"])
        self.assertEqual(self.icp.get_str("linkedin.access_token"), "LI-OLD")

    def test_linkedin_is_renewed_when_allowed(self):
        self.icp.set_str("linkedin.refresh_token", "R")
        self.left = 5 * DAY
        item = self._linkedin()
        self.assertTrue(item["ok"], item)
        self.assertEqual(self.icp.get_str("linkedin.access_token"), "LI-NEW")
        self.assertEqual(self.icp.get_str("linkedin.refresh_token"), "R", "Si no llega otra, sigue la misma")
        self.icp.set_str("linkedin.access_token", "LI-OLD")
        self.renewal = FakeResponse({"error": "invalid_grant"}, 400)
        item = self._linkedin()
        self.assertFalse(item["ok"])
        self.assertIn("No se pudo renovar", item["text"])
        self.assertEqual(self.icp.get_str("linkedin.access_token"), "LI-OLD")

    def test_alert_is_not_repeated_every_night(self):
        self.left = 8 * DAY
        self.Health._cron_check()
        self.Health._cron_check()
        self.assertEqual(len(self.sent), 1)
        self.left = 2 * DAY
        self.Health._cron_check()
        self.assertEqual(len(self.sent), 2, "Empeoró: avisa otra vez")
        with freeze_time(fields.Datetime.now() + timedelta(days=8)):
            self.Health._cron_check()
        self.assertEqual(len(self.sent), 3, "Recordatorio semanal")
        self.left = 40 * DAY
        self.Health._cron_check()
        self.left = 8 * DAY
        self.Health._cron_check()
        self.assertEqual(len(self.sent), 4, "Se arregló y volvió a fallar")

    @mute_logger(LOGGER)
    def test_no_internet_is_not_a_bad_token(self):
        self.left = None
        self.Health._cron_check()
        self.assertFalse(self.sent)

    def test_google_tiktok_and_pages(self):
        self.icp.set_str("gl_google.refresh_token", "GR")
        self.icp.set_str("gl_facebook.app_id", "")
        self.icp.set_str("gl_facebook.meta_system_user_access_token", "SYS")
        self.icp.set_str("gl_facebook.meta_system_user_token_expires_at", "")
        self.env["res.partner"].sudo().create([
            {"name": "Con error", "facebook_page_id": "1", "facebook_page_token_error": "sin permiso"},
            {"name": "Sin clave", "tiktok_access_token": "T"}])
        self.google = FakeResponse({"error": "invalid_grant"}, 400)
        self.Health._cron_check()
        self.assertEqual({item["name"] for item in self.sent[0]},
                         {"Google", "Página de Facebook de Con error", "TikTok de Sin clave"})

    def test_button_only_for_admins(self):
        action = self.env["res.config.settings"].create({}).action_check_tokens()
        result = str(self.env["gl.token.check"].browse(action["res_id"]).result)
        self.assertRegex(result, r"✅.*LinkedIn.*vence en (39|40) días")
        user = new_test_user(self.env, login="gl_tokens_user", groups="base.group_user")
        with self.assertRaises(AccessError):
            self.env["res.config.settings"].with_user(user).action_check_tokens()


@tagged("post_install", "-at_install")
class TestTokenAlertMail(TransactionCase):

    @mute_logger(LOGGER)
    def test_mail_escapes_text(self):
        self.env.ref("base.user_admin").partner_id.email = "admin@example.com"
        with patch.object(type(self.env["mail.mail"]), "send", lambda *a, **kw: True):
            self.env["gl.token.health"]._send_alert([{"name": "LinkedIn", "text": "<b>vence</b>"}])
        mail = self.env["mail.mail"].search([], order="id desc", limit=1)
        self.assertEqual(mail.email_to, "admin@example.com")
        self.assertIn("&lt;b&gt;vence", mail.body_html)
