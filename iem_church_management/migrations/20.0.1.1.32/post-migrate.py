from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    # The cron data is noupdate: turn it on once, whoever turns it off later is respected.
    env = api.Environment(cr, SUPERUSER_ID, {})
    env["iem.church.weekly.attendance"]._schedule_monthly_attendance_cron()
    env.ref("iem_church_management.cron_church_email_monthly_attendance").active = True
