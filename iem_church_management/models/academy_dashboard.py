from dateutil.relativedelta import relativedelta

from odoo import fields, models, _


class IemAcademyDashboard(models.Model):
    _name = "iem.academy.dashboard"
    _description = "IEM Academy Dashboard"

    name = fields.Char(string="Nombre", required=True)
    month_enrollment_count = fields.Integer(string="Inscripciones del mes", compute="_compute_month_stats")
    month_attendance_rate = fields.Float(string="Asistencia promedio", compute="_compute_month_stats", digits=(16, 1))

    def _compute_month_stats(self):
        month_start = fields.Date.context_today(self).replace(day=1)
        next_month = month_start + relativedelta(months=1)
        enrollments = self.env["academia.inscripcion.member"].search_count([
            ("create_date", ">=", month_start), ("create_date", "<", next_month),
        ])
        attendance = self.env["academia.asistencia.line"]._read_group(
            [("asistencia_id.attendance_date", ">=", month_start), ("asistencia_id.attendance_date", "<", next_month)],
            groupby=["present"],
            aggregates=["__count"],
        )
        counts = dict(attendance)
        total = sum(counts.values())
        rate = round(100.0 * counts.get(True, 0) / total, 1) if total else 0.0
        for dashboard in self:
            dashboard.month_enrollment_count = enrollments
            dashboard.month_attendance_rate = rate

    def _coming_soon_action(self, title):
        self.ensure_one()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": title,
                "message": _("Este módulo se habilitará en la siguiente fase."),
                "type": "info",
                "sticky": False,
            },
        }

    def action_open_enrollment(self):
        self.ensure_one()
        return self.env.ref("iem_church_management.academia_action_inscripcion").read()[0]

    def action_open_courses(self):
        self.ensure_one()
        return self.env.ref("iem_church_management.academia_action_cursos").read()[0]

    def action_open_attendance(self):
        self.ensure_one()
        return self.env.ref("iem_church_management.academia_action_asistencia").read()[0]

    def action_open_monthly_fees(self):
        return self._coming_soon_action(_("Mensualidades"))

    def action_open_teacher_schedule(self):
        return self._coming_soon_action(_("Escala de maestros"))

    def action_reports_dropdown_placeholder(self):
        return True

    def action_report_attendance_placeholder(self):
        return True
