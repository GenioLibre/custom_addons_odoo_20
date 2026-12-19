# -*- coding: utf-8 -*-
"""Permisos por grupo: lectura para internos, edición para Tareas: Usuario,
borrado y configuración para Tareas: Administrador."""

from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user


@tagged("post_install", "-at_install")
class TestAccessRights(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.internal = new_test_user(cls.env, login="gl_acl_internal", groups="base.group_user")
        cls.task_user = new_test_user(cls.env, login="gl_acl_user",
                                      groups="base.group_user,gl_geniolibre.group_project_task_user")
        cls.task_admin = new_test_user(cls.env, login="gl_acl_admin",
                                       groups="base.group_user,gl_geniolibre.group_project_task_admin")

    def _access(self, model, user):
        Model = self.env[model].with_user(user)
        return {op for op in ("read", "create", "write", "unlink") if Model.has_access(op)}

    def test_operational_models(self):
        for model in ("project.marketing", "marketing.meta.campaign", "marketing.meta.adset",
                      "marketing.meta.ad", "gl.contenido.flujo", "gl.marketing.intelligence",
                      "gl.social.reports"):
            with self.subTest(model=model):
                self.assertEqual(self._access(model, self.internal), {"read"})
                self.assertEqual(self._access(model, self.task_user), {"read", "create", "write"})
                self.assertEqual(self._access(model, self.task_admin), {"read", "create", "write", "unlink"})

    def test_configuration_models(self):
        for model in ("red.social", "red.social_reporte", "gl.project.web.type", "gl.tiktok.privacy.option",
                      "facebook.ad.account", "google.ads.account", "linkedin.organization",
                      "facebook.ad.campaigns", "google.ad.campaigns", "gl.credentials"):
            with self.subTest(model=model):
                self.assertEqual(self._access(model, self.internal), {"read"})
                self.assertEqual(self._access(model, self.task_user), {"read"})
                self.assertEqual(self._access(model, self.task_admin), {"read", "create", "write", "unlink"})

    def test_task_user_can_run_content_flow(self):
        partner = self.env["res.partner"].create({"name": "Cliente ACL"})
        project = self.env["project.project"].create({"name": "Proyecto ACL", "partner_id": partner.id})
        Flow = self.env["gl.contenido.flujo"].with_user(self.task_user)
        flow = Flow.create({"name": "Flujo ACL", "project_id": project.id, "partner_id": partner.id}) \
            if "name" in Flow._fields else None
        if flow:
            flow.write({"name": "Flujo ACL editado"})
            self.assertEqual(flow.name, "Flujo ACL editado")
