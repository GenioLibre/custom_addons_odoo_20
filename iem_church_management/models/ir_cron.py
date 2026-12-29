from odoo import _, models


class IrCron(models.Model):
    _inherit = "ir.cron"

    def method_direct_trigger(self):
        self.ensure_one()
        monthly_cron = self.env.ref(
            "iem_church_management.cron_church_email_monthly_attendance",
            raise_if_not_found=False,
        )
        if self != monthly_cron:
            return super().method_direct_trigger()

        self.check_access("write")
        attendance = self.env["iem.church.weekly.attendance"].with_user(self.user_id)
        # Apart from the automatic run: it neither moves its date nor counts as the email of the month.
        sent, problems = attendance._send_monthly_attendance(author=self.env.user.partner_id, manual=True)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Reporte mensual de células"),
                "message": " ".join([_("Correos en cola: %s.", sent), *problems]),
                "type": "warning" if problems else "success",
                "sticky": bool(problems),
            },
        }
