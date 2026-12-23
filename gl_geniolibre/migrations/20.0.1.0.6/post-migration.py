# -*- coding: utf-8 -*-
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """El cron está en noupdate: pasa a las 22:00 en las bases que ya lo tenían."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env["gl.social.daily"]._schedule_social_metrics_cron()
