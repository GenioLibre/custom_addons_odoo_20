# -*- coding: utf-8 -*-
import json

from odoo import api, fields, models
from odoo.exceptions import UserError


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
    focus_keyword = fields.Char(string='Keyword principal')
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
    gsc_clicks_prev = fields.Integer(string='Clics (28d anteriores)')
    gsc_queries = fields.Text(string='Búsquedas (JSON)', help='Búsquedas de Search Console de los últimos 28 días.')
    gsc_queries_display = fields.Text(string='Búsquedas', compute='_compute_gsc_queries_display')
    is_technical = fields.Boolean(string='Página técnica', index=True,
                                  help='Carrito, checkout, mi cuenta, etiquetas, autor... No debería indexarse '
                                       'y no se audita como página de contenido.')
    technical_reason = fields.Char(string='Tipo técnico')
    robots_noindex = fields.Boolean(string='Noindex (en la web)', help='La página lleva meta robots noindex.')
    yoast_noindex = fields.Boolean(string='Noindex en plugin SEO')
    ai_score = fields.Integer(string='Nota IA', help='0-100, del análisis página a página con IA.')
    ai_summary = fields.Text(string='Análisis IA')
    ai_headings = fields.Text(string='Encabezados recomendados (IA)', readonly=True,
                              help='Estructura que recomienda la IA. Se aplica a mano en WordPress.')
    headings_display = fields.Text(string='Encabezados actuales', compute='_compute_headings_display')
    ai_audit_date = fields.Datetime(string='Fecha análisis IA', readonly=True)
    ai_audited_hash = fields.Char(readonly=True)
    issue_ids = fields.One2many('gl.seo.issue', 'page_id', string='Problemas')
    issue_count = fields.Integer(compute='_compute_issue_count')
    proposal_ids = fields.One2many('gl.seo.proposal', 'page_id', string='Propuestas')

    _site_url_uniq = models.Constraint('UNIQUE(website_id, url)', 'La página ya existe.')

    @api.depends('title', 'meta_description')
    def _compute_lengths(self):
        for rec in self:
            rec.title_length = len(rec.title or '')
            rec.meta_length = len(rec.meta_description or '')

    def _get_queries(self):
        self.ensure_one()
        try:
            return json.loads(self.gsc_queries or '[]')
        except ValueError:
            return []

    def _compute_gsc_queries_display(self):
        for rec in self:
            rec.gsc_queries_display = '\n'.join(
                '%s — %s impr., %s clics, pos. %s' % (q['query'], int(q['impressions']), int(q['clicks']),
                                                       q['position']) for q in rec._get_queries()) or False

    def _compute_headings_display(self):
        for rec in self:
            try:
                heads = json.loads(rec.raw_data or '{}').get('headings') or []
            except ValueError:
                heads = []
            rec.headings_display = '\n'.join(
                '%sH%s  %s%s' % ('    ' * (level - 1), level, text or self.env._('(vacío)'),
                                 self.env._('   [tema: cabecera/pie]') if tpl else '')
                for level, text, tpl in heads) or False

    def _compute_issue_count(self):
        for rec in self:
            rec.issue_count = len(rec.issue_ids.filtered(lambda i: i.audit_id == rec.last_audit_id))

    # ============================================================ acciones
    def action_noindex(self):
        """No indexar en Yoast o Rank Math (también la saca del sitemap). Queda como propuesta aplicada y reversible."""
        Proposal = self.env['gl.seo.proposal']
        proposals = Proposal
        for page in self:
            if not page.wp_id:
                raise UserError(self.env._(
                    '"%s" no es una página o entrada de WordPress (por ejemplo, un archivo de etiquetas). '
                    'Desactívalo en los ajustes de Yoast o Rank Math para ese tipo de archivo.', page.url))
            if page.website_id.connection_state != 'ok':
                raise UserError(self.env._('La web "%s" no está conectada.', page.website_id.name))
            page.website_id._check_seo_plugin()
            existing = Proposal.search([('page_id', '=', page.id), ('proposal_type', '=', 'noindex'),
                                        ('state', 'in', ('proposed', 'approved', 'error'))], limit=1)
            if existing:
                existing.state = 'approved'
                proposals |= existing
                continue
            proposals |= Proposal.create({
                'website_id': page.website_id.id, 'page_id': page.id, 'proposal_type': 'noindex',
                'wp_object_id': page.wp_id, 'target_url': page.url, 'state': 'approved',
                'reason': page.technical_reason and self.env._('Página técnica: %s', page.technical_reason),
            })
        proposals.action_apply()
        failed = proposals.filtered(lambda p: p.state == 'error')
        if failed:
            raise UserError('\n'.join(failed.mapped(lambda p: '%s: %s' % (p.target_url, p.error_message))))
        proposals.page_id.write({'yoast_noindex': True, 'robots_noindex': True})
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'type': 'success', 'next': {'type': 'ir.actions.act_window_close'},
                       'message': self.env._('%s página(s) marcadas como "No indexar" en el plugin SEO. '
                                             'Se puede revertir desde Propuestas.', len(proposals))},
        }

    def action_ai_audit(self):
        """Analiza ahora con IA las páginas seleccionadas."""
        pages = self.filtered(lambda p: not p.is_technical and p.status_code == 200)
        if not pages:
            raise UserError(self.env._('Solo se analizan páginas de contenido que respondan bien (HTTP 200).'))
        if len(pages) > 20:
            raise UserError(self.env._('Selecciona como máximo 20 páginas: cada una es una llamada a la IA.'))
        done = 0
        for website in pages.website_id:
            done += website._ai_audit_pages(pages.filtered(lambda p: p.website_id == website))
        if not done:
            raise UserError(self.env._('La IA no pudo analizar las páginas. Revisa el registro de Odoo o '
                                       'pulsa "Probar IA" en Ajustes.'))
        return True
