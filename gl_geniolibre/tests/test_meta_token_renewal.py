# -*- coding: utf-8 -*-
"""Renovación automática del token del usuario del sistema de Meta."""
import time
from unittest.mock import patch

import requests

from odoo.tests import tagged
from odoo.tests.common import TransactionCase


class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


@tagged("post_install", "-at_install")
class TestMetaTokenRenewal(TransactionCase):

    def setUp(self):
        super().setUp()
        self.icp = self.env["ir.config_parameter"].sudo()
        for key, value in {
            "gl_facebook.app_id": "APP",
            "gl_facebook.secret": "SECRET",
            "gl_facebook.api_version": "v20.0",
            "gl_facebook.meta_system_user_access_token": "OLD-TOKEN",
            "gl_facebook.meta_system_user_token_expires_at": "",
        }.items():
            self.icp.set_str(key, value)

    def _run(self, debug_payload, post_payload=None):
        def fake_get(url, params=None, **kw):
            return _Resp(debug_payload)

        def fake_post(url, data=None, **kw):
            self.posted = data
            return _Resp(post_payload or {"access_token": "NEW-TOKEN", "expires_in": 60 * 86400})

        self.posted = None
        with patch("requests.get", fake_get), patch("requests.post", fake_post):
            self.env["res.config.settings"]._cron_meta_system_user_token_maintenance()

    def _token(self):
        return self.icp.get_str("gl_facebook.meta_system_user_access_token")

    def test_renews_when_expiring_soon(self):
        self._run({"data": {"is_valid": True, "expires_at": int(time.time()) + 3 * 86400}})
        self.assertEqual(self.posted["access_token"], "OLD-TOKEN")
        self.assertEqual(self._token(), "NEW-TOKEN")
        self.assertEqual(self.icp.get_str("gl_facebook.meta_system_user_token_state"), "valid")
        self.assertTrue(self.icp.get_str("gl_facebook.meta_system_user_token_expires_at"))

    def test_keeps_token_when_far_from_expiring(self):
        self._run({"data": {"is_valid": True, "expires_at": int(time.time()) + 40 * 86400}})
        self.assertIsNone(self.posted)
        self.assertEqual(self._token(), "OLD-TOKEN")

    def test_bad_meta_answer_does_not_crash_or_leak(self):
        self._run(ValueError("no es JSON"))
        self.assertEqual(self._token(), "OLD-TOKEN")
        with patch("requests.get", side_effect=requests.exceptions.ConnectionError(
                "https://graph.facebook.com/debug_token?input_token=OLD-TOKEN&access_token=APP|SECRET")):
            self.env["res.config.settings"]._cron_meta_system_user_token_maintenance()
        error = self.icp.get_str("gl_facebook.meta_system_user_token_last_error")
        self.assertTrue(error)
        self.assertNotIn("OLD-TOKEN", error)
        self.assertNotIn("SECRET", error)
