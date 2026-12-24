from odoo import api, fields, models


class CalendarCalendar(models.Model):
    _inherit = "calendar.calendar"

    iem_is_public = fields.Boolean(
        string="Calendario público",
        copy=False,
        # Only these users may decide which calendars are published on the website.
        groups="iem_church_management.group_iem_admin,"
               "iem_church_management.group_iem_pastor_gobierno,"
               "iem_church_management.group_iem_pastor,"
               "base.group_system",
        help="Los eventos públicos de este calendario se muestran en la página web.",
    )

    @api.onchange("iem_is_public")
    def _onchange_iem_is_public(self):
        # New calendars are private by default, which would leave the website empty.
        if self.iem_is_public:
            self.calendar_default_privacy = "public"
