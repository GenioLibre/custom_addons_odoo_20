# -*- coding: utf-8 -*-
from odoo import fields, models


class GlSeoMetric(models.Model):
    _name = 'gl.seo.metric'
    _description = 'Métricas SEO (foto de 28 días)'
    _order = 'date desc'

    website_id = fields.Many2one('gl.seo.website', required=True, ondelete='cascade', index=True)
    date = fields.Date(string='Hasta', required=True)
    clicks = fields.Integer(string='Clics')
    impressions = fields.Integer(string='Impresiones')
    ctr = fields.Float(string='CTR', digits=(6, 4))
    position = fields.Float(string='Posición media', digits=(5, 1))
    organic_sessions = fields.Integer(string='Sesiones orgánicas')
    organic_engaged = fields.Integer(string='Sesiones con interacción')
    organic_conversions = fields.Integer(string='Conversiones orgánicas')
    psi_performance = fields.Integer(string='PageSpeed (móvil)')
    lcp_ms = fields.Integer(string='LCP (ms)')
    inp_ms = fields.Integer(string='INP (ms)')
    cls = fields.Float(string='CLS', digits=(4, 2))
