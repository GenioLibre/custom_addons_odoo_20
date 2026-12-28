# -*- coding: utf-8 -*-
from odoo import api, fields, models


class GlSeoAudit(models.Model):
    _name = 'gl.seo.audit'
    _description = 'Auditoría SEO'
    _inherit = ['mail.thread']
    _order = 'date desc, id desc'

    name = fields.Char(compute='_compute_name', store=True)
    website_id = fields.Many2one('gl.seo.website', required=True, ondelete='cascade', index=True)
    date = fields.Datetime(default=fields.Datetime.now, required=True)
    state = fields.Selection([('queued', 'En cola'), ('running', 'En curso'), ('done', 'Terminada'), ('error', 'Error'), ('cancel', 'Cancelada')],
                             default='running', tracking=True)
    score = fields.Integer(string='Puntuación')
    pages_crawled = fields.Integer(string='Páginas')
    duration = fields.Integer(string='Duración (s)')
    tokens_used = fields.Integer(string='Tokens IA')
    summary = fields.Text(string='Resumen')
    site_data = fields.Text(string='Datos del sitio (JSON)')
    error_message = fields.Text()
    issue_ids = fields.One2many('gl.seo.issue', 'audit_id', string='Problemas')
    proposal_ids = fields.One2many('gl.seo.proposal', 'audit_id', string='Propuestas')
    critical_count = fields.Integer(compute='_compute_counts', store=True)
    high_count = fields.Integer(compute='_compute_counts', store=True)
    issue_count = fields.Integer(compute='_compute_counts', store=True)

    @api.depends('website_id.name', 'date')
    def _compute_name(self):
        for rec in self:
            rec.name = '%s - %s' % (rec.website_id.name or '', fields.Date.to_string(rec.date) if rec.date else '')

    @api.depends('issue_ids.severity')
    def _compute_counts(self):
        for rec in self:
            rec.issue_count = len(rec.issue_ids)
            rec.critical_count = len(rec.issue_ids.filtered(lambda i: i.severity == 'critical'))
            rec.high_count = len(rec.issue_ids.filtered(lambda i: i.severity == 'high'))

    def action_cancel(self):
        """Cancela una auditoría en cola o en curso. Si ya estaba corriendo, el proceso en segundo plano
        falla al intentar guardar el resultado y no sobrescribe la cancelación."""
        self.filtered(lambda a: a.state in ('queued', 'running')).write({
            'state': 'cancel', 'error_message': self.env._('Cancelada por %s.', self.env.user.name)})
        return True

    def _add_issues(self, issues, page=None, source='rules'):
        self.ensure_one()
        self.env['gl.seo.issue'].create([{
            'audit_id': self.id,
            'page_id': page.id if page else False,
            'code': i['code'],
            'severity': i['severity'],
            'message': i['message'],
            'recommendation': i.get('recommendation'),
            'fixable': i.get('fixable', False),
            'source': source,
        } for i in issues])


class GlSeoIssue(models.Model):
    _name = 'gl.seo.issue'
    _description = 'Problema SEO'
    _order = 'severity_order, code'

    audit_id = fields.Many2one('gl.seo.audit', required=True, ondelete='cascade', index=True)
    website_id = fields.Many2one(related='audit_id.website_id', store=True, index=True)
    page_id = fields.Many2one('gl.seo.page', ondelete='cascade', index=True)
    url = fields.Char(related='page_id.url')
    code = fields.Char(required=True, index=True)
    severity = fields.Selection([('critical', 'Crítico'), ('high', 'Alto'), ('medium', 'Medio'), ('low', 'Bajo')],
                                required=True)
    severity_order = fields.Integer(compute='_compute_severity_order', store=True)
    message = fields.Char(required=True)
    recommendation = fields.Char()
    fixable = fields.Boolean(string='Automatizable')
    source = fields.Selection([('rules', 'Reglas'), ('gsc', 'Search Console'), ('ai', 'IA')], string='Origen', default='rules',
                              required=True, index=True)

    @api.depends('severity')
    def _compute_severity_order(self):
        order = {'critical': 0, 'high': 1, 'medium': 2, 'low': 3}
        for rec in self:
            rec.severity_order = order.get(rec.severity, 9)
