# -*- coding: utf-8 -*-
from odoo import api, fields, models


class GlSeoPage(models.Model):
    _name = 'gl.seo.page'
    _description = 'Página rastreada'
    _order = 'gsc_impressions desc, url'
    _rec_name = 'url'

    website_id = fields.Many2one('gl.seo.website', required=True, ondelete='cascade', index=True)
    url = fields.Char(required=True, index=True)
    wp_id = fields.Integer(string='ID WordPress')
    wp_type = fields.Char(string='Tipo')
    last_audit_id = fields.Many2one('gl.seo.audit', ondelete='set null')
    last_crawl = fields.Datetime()
    status_code = fields.Integer(string='HTTP')
    response_ms = fields.Integer(string='Respuesta (ms)')
    title = fields.Char()
    title_length = fields.Integer(compute='_compute_lengths', store=True)
    meta_description = fields.Text()
    meta_length = fields.Integer(compute='_compute_lengths', store=True)
    focus_keyword = fields.Char(string='Keyword Yoast')
    h1 = fields.Char(string='H1')
    canonical = fields.Char()
    word_count = fields.Integer(string='Palabras')
    img_missing_alt_count = fields.Integer(string='Imgs sin alt')
    schema_types = fields.Char(string='Schema')
    content_hash = fields.Char()
    content_changed = fields.Boolean(string='Contenido cambiado')
    raw_data = fields.Text(string='Datos del rastreo (JSON)')
    gsc_clicks = fields.Integer(string='Clics (28d)')
    gsc_impressions = fields.Integer(string='Impresiones (28d)')
    gsc_ctr = fields.Float(string='CTR %', digits=(5, 2))
    gsc_position = fields.Float(string='Posición', digits=(5, 1))
    issue_ids = fields.One2many('gl.seo.issue', 'page_id', string='Problemas')
    issue_count = fields.Integer(compute='_compute_issue_count')
    proposal_ids = fields.One2many('gl.seo.proposal', 'page_id', string='Propuestas')

    _site_url_uniq = models.Constraint('UNIQUE(website_id, url)', 'La página ya existe.')

    @api.depends('title', 'meta_description')
    def _compute_lengths(self):
        for rec in self:
            rec.title_length = len(rec.title or '')
            rec.meta_length = len(rec.meta_description or '')

    def _compute_issue_count(self):
        for rec in self:
            rec.issue_count = len(rec.issue_ids.filtered(lambda i: i.audit_id == rec.last_audit_id))
