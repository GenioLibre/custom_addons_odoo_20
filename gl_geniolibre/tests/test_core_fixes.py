# -*- coding: utf-8 -*-
"""Ajustes, contadores de publicación, crons de publicación y protección de secretos."""

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user
from odoo.tools import mute_logger

from odoo.addons.gl_geniolibre.models import gl_credentials


@tagged("post_install", "-at_install")
class TestCoreFixes(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = new_test_user(
            cls.env, login="gl_core_user",
            groups="base.group_user,project.group_project_user,gl_geniolibre.group_project_task_user",
        )
        cls.admin = new_test_user(cls.env, login="gl_core_admin", groups="base.group_user")
        cls.partner = cls.env["res.partner"].create({
            "name": "Cliente tokens",
            "tiktok_access_token": "tt-secret",
            "facebook_page_access_token": "fb-secret",
        })
        cls.project = cls.env["project.project"].create({
            "name": "Proyecto marketing",
            "partner_id": cls.partner.id,
            "project_type": "marketing",
            "plan_post": 4,
        })

    def _task(self, **vals):
        return self.env["project.task"].create({
            "name": "Post", "project_id": self.project.id, "partner_id": self.partner.id, **vals,
        })

    @contextmanager
    def _no_cron_commit(self):
        with patch.object(type(self.env["ir.cron"]), "_commit_progress", MagicMock(return_value=60.0)):
            yield

    def test_settings_read_and_save_task_groups(self):
        settings = self.env["res.config.settings"].create({
            "project_task_users": [Command.set(self.user.ids)],
            "project_task_delete_users": [Command.set(self.admin.ids)],
        })
        settings.execute()
        user_group = self.env.ref("gl_geniolibre.group_project_task_user")
        admin_group = self.env.ref("gl_geniolibre.group_project_task_admin")
        self.assertIn(self.user, user_group.user_ids)
        self.assertEqual(admin_group.user_ids, self.admin)
        values = self.env["res.config.settings"].get_values()
        self.assertEqual(values["project_task_delete_users"], [Command.set(self.admin.ids)])

    def test_publication_counts(self):
        self._task(tipo="feed", post_estado="Publicado")
        self._task(tipo="feed", post_estado="Publicado")
        self._task(tipo="feed", post_estado="Programado")
        self.project.invalidate_recordset(["post_progress"])
        self.assertEqual(self.project.post_progress, "2 de 4 posts")
        self.assertEqual(self.project.reel_progress, "0 de 0 reels")

    def test_cron_publishes_due_posts_and_isolates_errors(self):
        now = fields.Datetime.now()
        ok = self._task(post_estado="Programado", fecha_publicacion=now)
        bad = self._task(post_estado="Programado", fecha_publicacion=now)
        later = self._task(post_estado="Programado", fecha_publicacion=fields.Datetime.add(now, days=1))
        Task = type(self.env["project.task"])

        def fake_publish(task_self):
            if task_self == bad:
                task_self.write({"name": "cambio que debe deshacerse"})
                raise ValueError("fallo de red con access_token=abcdefghijklmnopqrstuvwxyz123456")
            task_self.write({"post_estado": "Publicado"})
            return True

        with patch.object(Task, "publicar_post", fake_publish), self._no_cron_commit(), \
                mute_logger("odoo.addons.gl_geniolibre.models.project_task"):
            self.env["project.task"]._cron_publish_scheduled_posts()

        self.assertEqual(ok.post_estado, "Publicado")
        self.assertEqual(bad.post_estado, "Error")
        self.assertEqual(bad.name, "Post")
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz123456", bad.message_ids[:1].body)
        self.assertEqual(later.post_estado, "Programado")

    def test_tokens_hidden_from_users_but_usable(self):
        task = self._task().with_user(self.user)
        with self.assertRaises(AccessError):
            self.partner.with_user(self.user).tiktok_access_token
        self.assertTrue(self.partner.with_user(self.user).tiktok_connected)
        self.assertNotIn("tiktok_access_token", self.partner.with_user(self.user).fields_get())
        self.assertEqual(task.sudo().partner_tiktok_access_token, "tt-secret")
        with patch.object(type(self.env["ir.config_parameter"]), "get_str", return_value=""):
            self.assertEqual(task._get_instagram_access_tokens(), [("partner", "fb-secret")])

    def test_credentials_blocked_from_external_api(self):
        cred = self.env["gl.credentials"].create({
            "name": "Hosting", "password": "s3cret", "credenciales_id": self.partner.id,
        })
        Cred = self.env["gl.credentials"].with_user(self.user)
        with patch.object(gl_credentials, "_is_external_api_request", return_value=False):
            self.assertEqual(cred.with_user(self.user).read(["password"])[0]["password"], "s3cret")
        with patch.object(gl_credentials, "_is_external_api_request", return_value=True):
            with self.assertRaises(AccessError):
                Cred.search_read([], ["password"])
            with self.assertRaises(AccessError):
                Cred.browse(cred.id).read(["password"])
            with self.assertRaises(AccessError):
                Cred.create({"name": "otra"})
            partner = self.partner.with_user(self.user)
            partner.invalidate_recordset(["credenciales"])
            self.assertFalse(partner.read(["credenciales"])[0]["credenciales"])
