from odoo import fields, models

# Only these users may decide which calendar is published for a red.
_RED_CALENDAR_GROUPS = (
    "iem_church_management.group_iem_admin,"
    "iem_church_management.group_iem_pastor_gobierno,"
    "iem_church_management.group_iem_pastor,"
    "base.group_system"
)


class CalendarCalendar(models.Model):
    _inherit = "calendar.calendar"

    iem_red_id = fields.Many2one(
        "iem.church.red",
        string="Red",
        ondelete="restrict",
        copy=False,
        groups=_RED_CALENDAR_GROUPS,
        # Hide the redes that already belong to another calendar.
        domain="[('calendar_ids', 'not any', [('id', '!=', id)])]",
        help="Los eventos públicos de este calendario se muestran en la página web, "
             "en la red seleccionada. Cada red solo puede tener un calendario.",
    )

    _iem_red_unique = models.UniqueIndex(
        "(iem_red_id) WHERE iem_red_id IS NOT NULL",
        "Esta red ya tiene un calendario enlazado. Solo puede haber un calendario por red.",
    )


class IemChurchRed(models.Model):
    _inherit = "iem.church.red"

    calendar_ids = fields.One2many(
        "calendar.calendar", "iem_red_id", string="Calendario", groups=_RED_CALENDAR_GROUPS
    )
