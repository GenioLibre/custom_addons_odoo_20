# -*- coding: utf-8 -*-
import json

from odoo import api, fields, models
from odoo.exceptions import UserError

from ..services.wp_client import WpError

AI_POLICY = [
    ('unmanaged', 'No gestionar'),
    ('allow_all', 'Permitir todos'),
    ('allow_search', 'Búsqueda sí, entrenamiento no'),
    ('block_all', 'Bloquear todos'),
]


class GlSeoProposal(models.Model):
    _name = 'gl.seo.proposal'
    _description = 'Propuesta de cambio SEO'
    _inherit = ['mail.thread']
    _order = 'create_date desc, id desc'

    name = fields.Char(compute='_compute_name', store=True)
    website_id = fields.Many2one('gl.seo.website', required=True, ondelete='cascade', index=True)
    audit_id = fields.Many2one('gl.seo.audit', ondelete='set null')
    page_id = fields.Many2one('gl.seo.page', ondelete='set null')
    proposal_type = fields.Selection([
        ('post_meta', 'Título / meta (Yoast o Rank Math)'),
        ('image_alt', 'Alt de imagen'),
        ('robots', 'robots.txt'),
        ('llms', 'llms.txt'),
        ('noindex', 'No indexar (Yoast o Rank Math)'),
    ], string='Tipo', required=True)
    state = fields.Selection([
        ('proposed', 'Propuesta'),
        ('approved', 'Aprobada'),
        ('applied', 'Aplicada'),
        ('rejected', 'Rechazada'),
        ('reverted', 'Revertida'),
        ('error', 'Error'),
    ], default='proposed', required=True, tracking=True, index=True)
    wp_object_id = fields.Integer(string='ID objeto WordPress')
    target_url = fields.Char(string='URL')
    reason = fields.Text(string='Motivo (IA)')

    old_seo_title = fields.Char(string='Título actual')
    new_seo_title = fields.Char(string='Título propuesto')
    new_title_length = fields.Integer(compute='_compute_lengths')
    old_meta_description = fields.Text(string='Meta actual')
    new_meta_description = fields.Text(string='Meta propuesta')
    new_meta_length = fields.Integer(compute='_compute_lengths')
    old_focus_keyword = fields.Char(string='Keyword actual')
    new_focus_keyword = fields.Char(string='Keyword propuesta')
    old_alt = fields.Char(string='Alt actual')
    new_alt = fields.Char(string='Alt propuesto')
    old_content = fields.Text(string='Contenido actual')
    new_content = fields.Text(string='Contenido propuesto')
    old_ai_policy = fields.Selection(AI_POLICY, string='Política IA actual')
    new_ai_policy = fields.Selection(AI_POLICY, string='Política IA propuesta')

    rollback_data = fields.Text(string='Valores originales en WordPress (JSON)', readonly=True, copy=False)
    applied_date = fields.Datetime(readonly=True, copy=False)
    applied_by = fields.Many2one('res.users', readonly=True, copy=False)
    error_message = fields.Text(readonly=True, copy=False)

    clicks_before = fields.Integer(string='Clics antes (28d)')
    clicks_after = fields.Integer(string='Clics después (28d)')
    impressions_before = fields.Integer(string='Impresiones antes')
    impressions_after = fields.Integer(string='Impresiones después')
    position_before = fields.Float(string='Posición antes', digits=(5, 1))
    position_after = fields.Float(string='Posición después', digits=(5, 1))
    impact_measured = fields.Boolean(default=False)
    clicks_delta = fields.Integer(string='Δ Clics', compute='_compute_delta', store=True)

    @api.depends('proposal_type', 'page_id.url', 'target_url')
    def _compute_name(self):
        labels = dict(self._fields['proposal_type'].selection)
        for rec in self:
            rec.name = '%s: %s' % (labels.get(rec.proposal_type, ''), rec.page_id.url or rec.target_url or '')

    @api.depends('new_seo_title', 'new_meta_description')
    def _compute_lengths(self):
        for rec in self:
            rec.new_title_length = len(rec.new_seo_title or '')
            rec.new_meta_length = len(rec.new_meta_description or '')

    @api.depends('clicks_before', 'clicks_after', 'impact_measured')
    def _compute_delta(self):
        for rec in self:
            rec.clicks_delta = (rec.clicks_after - rec.clicks_before) if rec.impact_measured else 0

    # ============================================================ acciones
    def action_approve(self):
        self.filtered(lambda p: p.state in ('proposed', 'error')).write({'state': 'approved'})

    def action_reject(self):
        self.filtered(lambda p: p.state in ('proposed', 'approved', 'error')).write({'state': 'rejected'})

    def action_approve_and_apply(self):
        self.action_approve()
        return self.action_apply()

    def action_apply(self):
        for rec in self:
            if rec.state != 'approved':
                raise UserError(self.env._('Solo se aplican propuestas aprobadas.'))
            try:
                previous = rec._push(rollback=False)
            except WpError as e:
                rec.write({'state': 'error', 'error_message': str(e)})
                continue
            rec.write({
                'state': 'applied', 'applied_date': fields.Datetime.now(), 'applied_by': self.env.user.id,
                'error_message': False, 'rollback_data': json.dumps(previous or {}, ensure_ascii=False),
            })
        return True

    def action_revert(self):
        for rec in self:
            if rec.state != 'applied':
                continue
            try:
                rec._push(rollback=True)
            except WpError as e:
                raise UserError(str(e))
            rec.state = 'reverted'
        return True

    def _post_wp_warning(self, res):
        """El plugin avisa si hay un archivo físico (robots.txt / llms.txt) que tapa lo que escribe."""
        if res.get('warning'):
            body = self.env._('⚠️ WordPress: %s Bórralo del servidor (carpeta raíz de WordPress) o desde el '
                              'editor de robots.txt de Rank Math / Yoast para que se vean los cambios.',
                              res['warning'])
            self.message_post(body=body)
            self.website_id.message_post(body=body, message_type='comment', subtype_xmlid='mail.mt_comment')

    def _push(self, rollback=False):
        """Escribe en WordPress. Devuelve los valores previos que reporta el plugin."""
        self.ensure_one()
        wp = self.website_id._wp()
        prev = json.loads(self.rollback_data or '{}') if rollback else None
        if self.proposal_type in ('post_meta', 'noindex'):
            self.website_id._check_seo_plugin()
        if self.proposal_type == 'post_meta':
            vals = prev if rollback else {
                'seo_title': self.new_seo_title,
                'meta_description': self.new_meta_description,
                'focus_keyword': self.new_focus_keyword,
            }
            vals = {k: v for k, v in (vals or {}).items() if v is not None and k in (
                'seo_title', 'meta_description', 'focus_keyword')}
            return wp.update_post_seo(self.wp_object_id, **vals).get('previous')
        if self.proposal_type == 'image_alt':
            alt = (prev or {}).get('alt', self.old_alt or '') if rollback else self.new_alt
            return wp.update_media(self.wp_object_id, alt=alt).get('previous')
        if self.proposal_type == 'robots':
            if rollback:
                res = wp.set_robots(extra_rules=(prev or {}).get('extra_rules', ''),
                                    ai_policy=(prev or {}).get('ai_policy', 'unmanaged'))
            else:
                res = wp.set_robots(extra_rules=self.new_content or '', ai_policy=self.new_ai_policy)
            self._post_wp_warning(res)
            return res.get('previous')
        if self.proposal_type == 'noindex':
            noindex = bool((prev or {}).get('noindex')) if rollback else True
            res = wp.update_post_seo(self.wp_object_id, noindex=noindex).get('previous') or {}
            if 'noindex' not in res:
                raise WpError(self.env._('El plugin GL SEO Connector de esta web es antiguo: descarga la versión '
                                         '1.2.0 en Ajustes > SEO > Descargar Plugin e instálala.'))
            self.page_id.write({'yoast_noindex': noindex})
            return res
        if self.proposal_type == 'llms':
            content = (prev or {}).get('content', '') if rollback else self.new_content
            res = wp.set_llms(content or '')
            self._post_wp_warning(res)
            return res.get('previous')
        raise UserError(self.env._('Tipo de propuesta desconocido.'))
