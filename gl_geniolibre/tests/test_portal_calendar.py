# -*- coding: utf-8 -*-
"""Calendario de publicaciones en el portal: acceso y filtro de fechas."""

import json
from datetime import datetime

from odoo import Command
from odoo.tests import HttpCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestPortalCalendar(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.portal = new_test_user(cls.env, login="gl_portal_cal", password="gl_portal_cal", groups="base.group_portal")
        cls.project = cls.env["project.project"].create({"name": "Proyecto portal", "privacy_visibility": "portal"})
        cls.project.collaborator_ids = [Command.create({"partner_id": cls.portal.partner_id.id})]
        cls.other = cls.env["project.project"].create({"name": "Ajeno", "privacy_visibility": "followers"})
        Task = cls.env["project.task"].with_context(mail_create_nolog=True)
        cls.march = Task.create({"name": "Marzo", "project_id": cls.project.id,
                                 "fecha_publicacion": datetime(2026, 3, 10, 15, 0), "post_estado": "Programado"})
        cls.may = Task.create({"name": "Mayo", "project_id": cls.project.id,
                               "fecha_publicacion": datetime(2026, 5, 10, 15, 0)})

    def _events(self, project, **params):
        response = self.url_open(
            f"/my/projects/{project.id}/calendar/events",
            data=json.dumps({"jsonrpc": "2.0", "method": "call", "params": params}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_calendar_page_and_events(self):
        self.authenticate("gl_portal_cal", "gl_portal_cal")
        page = self.url_open(f"/my/projects/{self.project.id}/calendar")
        self.assertEqual(page.status_code, 200)
        self.assertIn('id="task_calendar"', page.text)

        result = self._events(self.project, start="2026-03-01T00:00:00Z", end="2026-03-31T00:00:00Z")["result"]
        self.assertEqual([event["title"] for event in result], ["Marzo"])
        self.assertEqual(result[0]["color"], "#17a2b8")

    def test_foreign_project_is_denied(self):
        self.authenticate("gl_portal_cal", "gl_portal_cal")
        self.assertIn("error", self._events(self.other))
        page = self.url_open(f"/my/projects/{self.other.id}/calendar", allow_redirects=False)
        self.assertEqual(page.status_code, 303)
