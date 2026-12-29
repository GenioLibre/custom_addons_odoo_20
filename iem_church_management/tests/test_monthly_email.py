from datetime import date
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged

from odoo.addons.iem_church_management.tests.test_security import IemScopeMixin


@tagged("post_install", "-at_install")
class TestMonthlyEmail(IemScopeMixin, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_scope()
        cls.attendance = cls.env["iem.church.weekly.attendance"]
        partner = cls.env["res.partner"].create
        cls.pastor = partner({"name": "Pastor", "email": "pastor@example.com"})
        cls.discipulador = partner({"name": "Discipulador", "email": "disc@example.com"})
        cls.red.pastor_id = cls.pastor
        cls.discipulado.discipulador_id = cls.discipulador
        cls.red_2, cls.red_3 = cls.env["iem.church.red"].create([
            {"name": "Red dos", "predio_id": cls.predio.id, "pastor_id": cls.pastor.id},
            {"name": "Red sin pastor", "predio_id": cls.predio.id},
        ])
        groups = cls.discipulado | cls.env["iem.church.discipulado"].create([
            {"name": "D2", "red_id": cls.red_2.id}, {"name": "D3", "red_id": cls.red_3.id},
        ])
        cls.env["iem.church.celula"].create([{"name": f"Célula {g.name}", "discipulado_id": g.id} for g in groups])
        cls.gobierno = cls.env["church.member"].create({
            "first_name": "Gobierno", "last_name": "Prueba", "email": "gobierno@example.com",
            "current_position": "pastor_gobierno", "predio_id": cls.predio.id,
        }).partner_id

    def _run(self, day, method="_cron_email_monthly_attendance", engine=None, **kwargs):
        Mail = self.env["mail.mail"]
        before = Mail.search([])
        report = type(self.env["ir.actions.report"])
        with (
            patch.object(type(self.attendance), "_report_today", lambda _self: day),
            patch.object(report, "_run_pdf_engine_without_processing", engine or (lambda *a, **k: b"%PDF-1.4")),
        ):
            getattr(self.attendance, method)(**kwargs)
        mails = Mail.search([]) - before
        ours = self.pastor | self.gobierno | self.discipulador
        return mails.filtered(lambda mail: mail.recipient_ids & ours)

    def test_one_email_each_with_pdf(self):
        self.assertFalse(self._run(date(2026, 12, 2)))
        mails = self._run(date(2026, 12, 3))
        self.assertEqual(mails.recipient_ids, self.pastor | self.gobierno)
        self.assertEqual(len(mails), 2)
        self.assertEqual(mails.attachment_ids.mapped("mimetype"), ["application/pdf"] * 2)
        for mail in mails:
            self.assertNotIn("Célula D2", mail.body_html)
            self.assertIn("Red dos", mail.body_html)
        by_partner = {mail.recipient_ids: mail for mail in mails}
        self.assertIn("Red sin pastor", by_partner[self.gobierno].body_html)
        self.assertNotIn("Red sin pastor", by_partner[self.pastor].body_html)
        self.assertFalse(self._run(date(2026, 12, 4)))

    def test_manual_run_leaves_the_automatic_one(self):
        cron = self.env.ref("iem_church_management.cron_church_email_monthly_attendance")
        self.assertTrue(cron.active)
        nextcall = cron.nextcall
        self.assertEqual(len(self._run(date(2026, 12, 1), "_send_monthly_attendance", manual=True)), 2)
        self.assertEqual(cron.nextcall, nextcall)
        self.assertEqual(len(self._run(date(2026, 12, 3))), 2)

    def test_failed_pdf_is_tried_again(self):
        calls = []

        def broken_once(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise ValueError("wkhtmltopdf")
            return b"%PDF-1.4"

        logger = "odoo.addons.iem_church_management.models.church_monthly_attendance"
        with self.assertLogs(logger, "ERROR"):
            first = self._run(date(2026, 12, 3), engine=broken_once)
        second = self._run(date(2026, 12, 4))
        self.assertEqual((len(first), len(second)), (1, 1))
        self.assertEqual((first | second).recipient_ids, self.pastor | self.gobierno)
