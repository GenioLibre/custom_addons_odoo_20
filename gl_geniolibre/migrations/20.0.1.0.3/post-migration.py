# -*- coding: utf-8 -*-
"""Programa la nueva actualización nocturna de Publicaciones Paga a las 23:00."""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    env["project.marketing"]._schedule_paid_refresh_cron()
