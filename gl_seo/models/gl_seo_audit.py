# -*- coding: utf-8 -*-
import json

from odoo import api, fields, models
from odoo.exceptions import UserError

from ..services.ai_client import AiError, manual_issue_prompt, parse_json
from ..services.fix_text import content_html, unverified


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

    def action_view_issues(self):
        """Problemas de esta auditoría en pantalla completa, agrupados por tipo (todos los alt juntos, etc.)."""
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': self.env._('Problemas: %s', self.name),
                'res_model': 'gl.seo.issue', 'view_mode': 'list,form', 'domain': [('audit_id', '=', self.id)],
                'context': {'search_default_group_category': 1}}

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


# Grupo de cada código, para ver juntos los problemas del mismo tipo (todos los alt, todos los títulos...)
ISSUE_CATEGORIES = [
    ('meta', 'Títulos y descripciones'),
    ('content', 'Contenido'),
    ('headings', 'Encabezados (H1-H6)'),
    ('images', 'Imágenes'),
    ('links', 'Enlaces'),
    ('google', 'Oportunidades en Google'),
    ('index', 'Indexación y rastreo'),
    ('speed', 'Velocidad'),
    ('ai_bots', 'Buscadores de IA'),
    ('social', 'Redes sociales'),
    ('conversion', 'Conversión'),
    ('other', 'Otros'),
]
CATEGORY_BY_CODE = {
    'meta': ('title_', 'desc_', 'dup_title', 'dup_desc', 'meta_multiple', 'nosnippet', 'gsc_title_gap', 'gsc_low_ctr'),
    'content': ('thin_content', 'ai_contenido', 'ai_intencion', 'ai_eeat', 'author_missing', 'date_missing',
                'gsc_lead_gap', 'trust_pages_missing', 'hidden_ai_instructions', 'lang_missing'),
    'headings': ('h1_', 'heading_', 'dup_h1', 'ai_estructura'),
    'images': ('img_alt',),
    'links': ('few_internal_links', 'ai_enlaces'),
    'google': ('gsc_',),
    'index': ('http_status', 'noindex', 'canonical_', 'soft_404', 'robots_', 'sitemap_', 'technical_', 'https_',
              'viewport_', 'schema_'),
    'speed': ('slow_ttfb', 'cwv_'),
    'ai_bots': ('ai_policy', 'ai_search', 'ai_user', 'llms_'),
    'social': ('og_',),
    'conversion': ('ai_conversion', 'gtm_'),
}


def issue_category(code):
    for cat, prefixes in CATEGORY_BY_CODE.items():
        if any(code == p or code.startswith(p) for p in prefixes):
            return cat
    return 'other'


class GlSeoIssue(models.Model):
    _name = 'gl.seo.issue'
    _description = 'Problema SEO'
    _rec_name = 'message'
    _order = 'severity_order, code'

    audit_id = fields.Many2one('gl.seo.audit', required=True, ondelete='cascade', index=True)
    website_id = fields.Many2one(related='audit_id.website_id', string='Web', store=True, index=True)
    page_id = fields.Many2one('gl.seo.page', string='Página', ondelete='cascade', index=True)
    url = fields.Char(related='page_id.url')
    code = fields.Char(string='Código', required=True, index=True)
    severity = fields.Selection([('critical', 'Crítico'), ('high', 'Alto'), ('medium', 'Medio'), ('low', 'Bajo')],
                                string='Gravedad', required=True)
    severity_order = fields.Integer(compute='_compute_severity_order', store=True)
    message = fields.Char(string='Problema', required=True)
    recommendation = fields.Char(string='Recomendación')
    fixable = fields.Boolean(string='Automatizable')
    category = fields.Selection(ISSUE_CATEGORIES, string='Tipo', compute='_compute_category', store=True, index=True)
    source = fields.Selection([('rules', 'Reglas'), ('gsc', 'Search Console'), ('ai', 'IA')], string='Origen', default='rules',
                              required=True, index=True)
    # Solución lista para aplicar (IA): texto para copiar o pasos a seguir
    fix_type = fields.Selection([('texto', 'Texto para pegar'), ('tecnico', 'Cambio técnico'), ('mixto', 'Texto y cambio técnico')],
                                string='Tipo de solución', readonly=True, copy=False)
    fix_summary = fields.Text(string='Qué hacer', readonly=True, copy=False)
    fix_where = fields.Text(string='Dónde', readonly=True, copy=False)
    fix_steps = fields.Text(string='Pasos', readonly=True, copy=False)
    fix_content = fields.Text(string='Para copiar y pegar', readonly=True, copy=False)
    fix_content_html = fields.Html(string='Texto con formato', compute='_compute_fix_content_html')
    fix_code = fields.Text(string='Código para pegar', readonly=True, copy=False)
    fix_missing = fields.Text(string='Datos que debes completar', readonly=True, copy=False)
    fix_date = fields.Datetime(string='Solución pedida', readonly=True, copy=False)
    fix_done = fields.Boolean(string='Resuelto', copy=False,
                              help='Lo arreglaste a mano. La próxima auditoría comprueba si de verdad desapareció.')
    manual_ai_enabled = fields.Boolean(compute='_compute_manual_ai_enabled')
    fix_prompt = fields.Text(string='Prompt', readonly=True, copy=False)
    fix_response = fields.Text(string='Respuesta', copy=False,
                               help='Pega aquí el JSON que devolvió el chat y pulsa "Procesar respuesta".')

    def _compute_manual_ai_enabled(self):
        enabled = (self.env['ir.config_parameter'].sudo().get_str('gl_seo.manual_ai') or '').lower() in ('true', '1')
        for rec in self:
            rec.manual_ai_enabled = enabled

    @api.depends('fix_content', 'fix_type')
    def _compute_fix_content_html(self):
        for rec in self:
            rec.fix_content_html = content_html(rec.fix_content, rec.fix_type)

    def action_mark_done(self):
        self.write({'fix_done': True})
        return True

    def action_reopen(self):
        self.write({'fix_done': False})
        return True

    def action_open(self):
        """Abre el problema en pantalla completa: desde la página, la ventana sería de solo lectura."""
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': self.env._('Problema'), 'res_model': self._name,
                'res_id': self.id, 'view_mode': 'form', 'views': [(False, 'form')]}

    # ------------------------------------------------------------------ solución con IA
    def _fix_ctx(self):
        """Contexto para resolver este problema: el problema, la página (si hay) y cómo está hecha la web."""
        self.ensure_one()
        site = self.website_id
        ctx = {'problema': {'mensaje': self.message, 'recomendacion': self.recommendation or '',
                            'codigo': self.code, 'gravedad': self.severity, 'origen': self.source}}
        sitio = dict(site._business_ctx(), url=site.url,
                     plugin_seo=dict(site._fields['seo_plugin'].selection).get(site.seo_plugin) or 'desconocido')
        if self.page_id:
            page = self.page_id
            raw = json.loads(page.raw_data or '{}')
            sitio.update(tema=raw.get('theme') or 'desconocido', constructor=raw.get('builder') or 'desconocido')
            full = site._page_audit_ctx(page, self.audit_id, biz={})
            full.pop('problemas_detectados_por_reglas', None)
            ctx['pagina'] = dict(full, tipo_wordpress=page.wp_type or '',
                                 es_producto_woocommerce='/producto/' in (page.url or '') or page.wp_type == 'product')
        else:
            first = site.page_ids.filtered(lambda p: p.raw_data)[:1]
            raw = json.loads(first.raw_data or '{}') if first else {}
            sitio.update(tema=raw.get('theme') or 'desconocido', constructor=raw.get('builder') or 'desconocido')
        ctx['sitio'] = sitio
        return ctx

    def _apply_fix(self, res):
        if not isinstance(res, dict):
            raise UserError(self.env._('La respuesta debe ser un objeto JSON { ... }.'))

        def lines(value):
            if isinstance(value, list):
                return [str(v).strip() for v in value if str(v).strip()]
            return [value.strip()] if isinstance(value, str) and value.strip() else []

        steps = lines(res.get('pasos'))
        steps = '\n'.join(s if s[:2].rstrip('.').isdigit() else '%s. %s' % (i, s) for i, s in enumerate(steps, 1))
        notes = (res.get('notas') or '').strip()
        if notes:
            steps = (steps + '\n\nNota: ' + notes).strip()
        content = (res.get('contenido') or '').strip()
        ctx = self._fix_ctx()
        # El problema lo redactó la IA: no sirve para comprobar si un dato es real.
        ctx.pop('problema')
        missing = lines(res.get('datos_faltantes')) + unverified(content, json.dumps(ctx, ensure_ascii=False))
        self.write({
            'fix_type': res.get('tipo') if res.get('tipo') in ('texto', 'tecnico', 'mixto') else 'tecnico',
            'fix_summary': (res.get('resumen') or '').strip(),
            'fix_where': (res.get('donde') or '').strip(),
            'fix_steps': steps,
            'fix_content': content,
            'fix_code': (res.get('codigo') or '').strip(),
            'fix_missing': '\n'.join('- ' + m for m in missing),
            'fix_date': fields.Datetime.now(), 'fix_done': False,
        })

    def action_ai_fix(self):
        """Pide a la IA la solución lista: texto para pegar o pasos exactos."""
        for issue in self:
            site = issue.website_id
            ai = site._get_ai_client()
            try:
                res = ai.issue_fix(issue._fix_ctx())
            except AiError as e:
                site._ai_budget_notify(ai)
                raise UserError(str(e))
            issue._apply_fix(res)
        return True

    def action_fix_prompt(self):
        for issue in self:
            issue.write({'fix_prompt': manual_issue_prompt(issue._fix_ctx()), 'fix_response': False})
        return True

    def action_fix_apply(self):
        self.ensure_one()
        if not (self.fix_response or '').strip():
            raise UserError(self.env._('Pega primero la respuesta del chat en el campo "Respuesta".'))
        try:
            res = parse_json(self.fix_response)
        except AiError as e:
            raise UserError(self.env._('La respuesta no es un JSON válido. Copia solo el objeto { ... }.\n%s', e))
        self._apply_fix(res)
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': 'success', 'message': self.env._('Listo. Mira la pestaña "Solución".'),
            'next': {'type': 'ir.actions.act_window_close'}}}

    @api.depends('code')
    def _compute_category(self):
        for rec in self:
            rec.category = issue_category(rec.code or '')

    @api.depends('severity')
    def _compute_severity_order(self):
        order = {'critical': 0, 'high': 1, 'medium': 2, 'low': 3}
        for rec in self:
            rec.severity_order = order.get(rec.severity, 9)
