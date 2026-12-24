from odoo.tools.sql import column_exists


def migrate(cr, version):
    # The website used to publish the calendars linked to an active red: keep the same ones published.
    # Odoo drops the old column once every module is loaded, after this script.
    if column_exists(cr, "calendar_calendar", "iem_red_id"):
        cr.execute("""
            UPDATE calendar_calendar calendar
               SET iem_is_public = TRUE
              FROM iem_church_red red
             WHERE red.id = calendar.iem_red_id AND red.active
        """)
