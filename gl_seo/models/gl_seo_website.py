# -*- coding: utf-8 -*-
import json
import logging
import re
import time
from datetime import datetime, time as day_time, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

from odoo import api, fields, models
from odoo.exceptions import UserError

from ..services import gsc_insights, rules, rules_source
from ..services.ai_client import AiBudgetError, AiClient, AiError, cf_neurons, slop_hits
from ..services.crawler import Crawler
from ..services.google_client import GoogleClient, GoogleError
from ..services.wp_client import WpClient, WpError

_logger = logging.getLogger(__name__)
MANAGER = 'gl_seo.group_gl_seo_manager'

MEDIA_URL = re.compile(r'\.(jpe?g|png|gif|webp|avif|svg|bmp|ico|pdf|mp4|webm|mp3|zip)(\?.*)?$', re.I)
# Páginas legales: tienen que existir, pero no compiten en Google; no merecen propuestas de título ni análisis IA.
LEGAL_URL = re.compile(r'/(t[eé]rminos|condiciones|terms|privacidad|privacy|cookies?|aviso-legal|legal|'
                       r'politica|pol[ií]tica|policy|reclamaciones|libro-de-reclamaciones|devoluciones|'
                       r'refund|shipping-policy)([-/]|$)', re.I)
TITLE_MAX = 60
# Promesas que la IA tiende a inventar: si salen en el título/meta y no en la página, se avisa (texto sin tildes).
CLAIM_TERMS = [('envío', r'\benvio|\bshipping\b'), ('delivery', r'\bdelivery\b'),
               ('todo el país', r'todo el pais|a nivel nacional|nationwide|a tod[oa] (el |la )?[a-z]{4,}'),
               ('gratis', r'\bgratis\b|\bfree\b'), ('garantía', r'\bgarantia|\bwarranty\b|\bguarantee'),
               ('entrega en 24 h / el mismo día', r'\b24 ?h|\bmismo dia\b|same[- ]day'),
               ('descuento', r'\bdescuento|\b\d+ ?% ?(off|dto)|\bdiscount'), ('stock', r'\bstock\b|in stock')]
DESC_MAX = 160
META_CODES = {'title_missing', 'title_short', 'title_long', 'desc_missing', 'desc_length', 'dup_title', 'dup_desc',
              'gsc_low_ctr', 'gsc_zero_clicks', 'gsc_title_gap'}
ROBOTS_CODES = {'ai_policy_mismatch', 'ai_search_blocked', 'ai_user_blocked', 'robots_no_sitemap', 'robots_missing'}
GSC_QUERY_ROWS = 10000
# El servidor se apaga a las 02:00: la última auditoría empieza antes de la 01:30 para que alcance a terminar.
AUDIT_FIRST_START, AUDIT_LAST_START = day_time(22, 0), day_time(1, 30)
GSC_DELAY_DAYS = 3  # Search Console tarda ~2-3 días en consolidar datos


class GlSeoWebsite(models.Model):
    _name = 'gl.seo.website'
    _description = 'Web WordPress'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'name'

    name = fields.Char(required=True, tracking=True)
    active = fields.Boolean(default=True)
    url = fields.Char(string='URL', required=True, help='URL canónica, con https://')

    # ---------------------------------------------------------- WordPress
    wp_user = fields.Char(string='Usuario WordPress', groups=MANAGER)
    wp_app_password = fields.Char(string='Application Password', groups=MANAGER, copy=False)
    connection_state = fields.Selection(
        [('pending', 'Sin conectar'), ('ok', 'Conectada'), ('error', 'Error')], default='pending', tracking=True)
    last_error = fields.Text(readonly=True)
    wp_version = fields.Char(readonly=True)
    yoast_version = fields.Char(readonly=True)
    rankmath_version = fields.Char(string='Rank Math Version', readonly=True)
    seo_plugin = fields.Selection([('yoast', 'Yoast SEO'), ('rankmath', 'Rank Math')], string='Plugin SEO',
                                  readonly=True, help='Donde se escriben títulos, metas y "No indexar".')
    connector_version = fields.Char(readonly=True)
    search_engines_blocked = fields.Boolean(readonly=True, help='"Disuadir a los motores de búsqueda" activo.')

    # -------------------------------------------------- Contexto de negocio
    partner_id = fields.Many2one('res.partner', string='Cliente',
                                 help='Su logo sale en el reporte PDF.')
    business_description = fields.Text(string='Descripción del negocio',
                                       help='Qué vende, a quién, diferenciales. La IA lo usa como contexto.')
    target_keywords = fields.Text(string='Keywords objetivo', help='Una por línea, de más a menos importante.')
    location = fields.Char(string='Ubicación / mercado', help='Ej: Lima, Perú')
    language = fields.Char(string='Idioma', default='es')
    competitors = fields.Text(string='Competidores', help='URLs, una por línea.')

    # --------------------------------------------------------------- Google
    gsc_site_url = fields.Char(string='Propiedad Search Console',
                               help='"sc-domain:midominio.com" o "https://midominio.com/"')
    ga4_property_id = fields.Char(string='ID propiedad GA4', help='Solo el número, ej: 412345678')
    gtm_account_id = fields.Char(string='GTM Account ID')
    gtm_container_id = fields.Char(string='GTM Container ID', help='ID numérico interno, no GTM-XXXX')

    # ------------------------------------------------------- Configuración
    ai_policy = fields.Selection([
        ('unmanaged', 'No gestionar'),
        ('allow_all', 'Permitir todos los bots de IA'),
        ('allow_search', 'Permitir búsqueda IA, bloquear entrenamiento'),
        ('block_all', 'Bloquear todos los bots de IA'),
    ], string='Política bots IA', default='allow_search', tracking=True)
    max_pages = fields.Integer(string='Máx. páginas a rastrear', default=200)
    ai_page_limit = fields.Integer(string='Máx. páginas por auditoría a la IA', default=15,
                                   help='Límite de consumo: solo las N páginas con más impresiones y problemas.')
    ai_image_limit = fields.Integer(string='Máx. imágenes por auditoría a la IA', default=20)
    ai_page_audit = fields.Boolean(string='Análisis IA página a página', default=True,
                                   help='El modelo potente revisa las páginas principales: intención de búsqueda, '
                                        'calidad del contenido, estructura, enlaces internos y conversión.')
    ai_audit_page_limit = fields.Integer(string='Máx. páginas a analizar con IA', default=10,
                                         help='Las páginas de contenido con más impresiones. Una página ya analizada '
                                              'no se repite hasta que cambie su contenido o pasen los días sin tocar.')
    exclude_patterns = fields.Text(string='URLs excluidas',
                                   help='Una por línea. Las URLs que contengan ese texto no se rastrean ni se auditan. '
                                        'Ej: /promo-antigua/')
    audit_interval_days = fields.Integer(string='Auditar cada (días)', default=7)
    next_audit_date = fields.Datetime(string='Próxima auditoría', default=fields.Datetime.now, copy=False)
    cooldown_days = fields.Integer(string='Días sin tocar una página tras un cambio', default=30)
    auto_apply_alt = fields.Boolean(string='Aplicar alt de imágenes sin aprobación')
    auto_apply_meta = fields.Boolean(string='Aplicar títulos/metas sin aprobación',
                                     help='No recomendado: mejor revisar antes.')

    # ----------------------------------------------------------- Relaciones
    page_ids = fields.One2many('gl.seo.page', 'website_id', string='Páginas')
    audit_ids = fields.One2many('gl.seo.audit', 'website_id', string='Auditorías')
    proposal_ids = fields.One2many('gl.seo.proposal', 'website_id', string='Propuestas')
    metric_ids = fields.One2many('gl.seo.metric', 'website_id', string='Métricas')
    last_audit_id = fields.Many2one('gl.seo.audit', compute='_compute_stats')
    last_score = fields.Integer(string='Puntuación', compute='_compute_stats')
    page_count = fields.Integer(compute='_compute_stats')
    pending_proposal_count = fields.Integer(compute='_compute_stats')
    audit_count = fields.Integer(compute='_compute_stats')

    _url_uniq = models.Constraint('UNIQUE(url)', 'Esta URL ya está registrada.')

    @api.depends('audit_ids.state', 'audit_ids.score', 'proposal_ids.state', 'page_ids')
    def _compute_stats(self):
        for rec in self:
            done = rec.audit_ids.filtered(lambda a: a.state == 'done').sorted('date', reverse=True)
            rec.last_audit_id = done[:1]
            rec.last_score = done[:1].score
            rec.page_count = len(rec.page_ids)
            rec.audit_count = len(rec.audit_ids)
            rec.pending_proposal_count = len(rec.proposal_ids.filtered(lambda p: p.state == 'proposed'))

    @api.onchange('url')
    def _onchange_url(self):
        if self.url:
            self.url = self.url.strip().rstrip('/')
            if not self.url.startswith('http'):
                self.url = 'https://' + self.url

    # ============================================================ clientes
    def _wp(self):
        self.ensure_one()
        rec = self.sudo()
        if not rec.wp_user or not rec.wp_app_password:
            raise UserError(self.env._('Configura usuario y Application Password de WordPress en "%s".', rec.name))
        return WpClient(rec.url, rec.wp_user, rec.wp_app_password)

    @api.model
    def _get_ai_client(self):
        icp = self.env['ir.config_parameter'].sudo()
        client = AiClient(
            icp.get_str('gl_seo.ai_base_url'),
            icp.get_str('gl_seo.ai_model'),
            api_key=icp.get_str('gl_seo.ai_api_key'),
            cheap_model=icp.get_str('gl_seo.ai_cheap_model'),
            send_images=(icp.get_str('gl_seo.ai_send_images') or '').lower() in ('true', '1'),
        )
        if client.is_cloudflare:
            client.before_call = self._ai_budget_check
            client.after_call = self._ai_budget_add
        return client

    # ---- límite diario de neuronas (Cloudflare Workers AI). Se reinicia a las 00:00 UTC, como Cloudflare.
    @api.model
    def _ai_neurons_today(self):
        icp = self.env['ir.config_parameter'].sudo()
        if icp.get_str('gl_seo.ai_neurons_day') != str(datetime.now(timezone.utc).date()):
            return 0.0
        try:
            return float(icp.get_str('gl_seo.ai_neurons_used') or 0)
        except ValueError:
            return 0.0

    @api.model
    def _ai_neurons_limit(self):
        try:
            return int(self.env['ir.config_parameter'].sudo().get_str('gl_seo.ai_daily_neurons') or 0) or 10000
        except ValueError:
            return 10000

    def _ai_budget_check(self):
        limit = self._ai_neurons_limit()
        # Margen de una llamada grande (~300 neuronas) para no pasarse del límite con la última.
        if self._ai_neurons_today() >= limit - 300:
            raise AiBudgetError(self.env._(
                'Se alcanzó el límite diario de IA: %(limit)s neuronas de Cloudflare (las gratis son 10 000). '
                'La IA se detiene hasta mañana a las 00:00 UTC. Para seguir pagando, sube el límite en '
                'Ajustes > SEO > Límite diario de neuronas (necesita el plan Workers Paid de Cloudflare).',
                limit=limit))

    def _ai_budget_add(self, model, prompt_tokens, completion_tokens):
        icp = self.env['ir.config_parameter'].sudo()
        used = self._ai_neurons_today() + cf_neurons(model, prompt_tokens, completion_tokens)
        icp.set_str('gl_seo.ai_neurons_day', str(datetime.now(timezone.utc).date()))
        icp.set_str('gl_seo.ai_neurons_used', '%.1f' % used)

    def _ai_budget_notify(self, ai, audit=None):
        """Avisa (una vez por web y auditoría) de que la IA se paró por el límite."""
        if not (ai and ai.budget_hit):
            return
        body = self.env._('⚠️ IA detenida: %s', ai.budget_hit)
        if audit:
            audit.message_post(body=body)
        self.message_post(body=body, message_type='comment', subtype_xmlid='mail.mt_comment')

    @api.model
    def _get_google_client(self):
        icp = self.env['ir.config_parameter'].sudo()
        return GoogleClient(icp.get_str('gl_seo.google_sa_json'), icp.get_str('gl_seo.psi_api_key'))

    def _business_ctx(self):
        return {
            'web': self.name,
            'negocio': (self.business_description or '')[:800],
            'keywords': [k.strip() for k in (self.target_keywords or '').splitlines() if k.strip()][:10],
            'ubicacion': self.location or '',
            'idioma': self.language or 'es',
        }

    # ============================================================ acciones
    def action_test_connection(self):
        for rec in self:
            try:
                st = rec._wp().status()
            except WpError as e:
                rec.write({'connection_state': 'error', 'last_error': str(e)})
                raise UserError(str(e))
            rec.write({
                'connection_state': 'ok', 'last_error': False,
                'wp_version': st.get('wp_version'),
                'yoast_version': st.get('yoast_version') or False,
                'rankmath_version': st.get('rankmath_version') or False,
                # Plugin < 1.2.0 no informa seo_plugin: solo sabía escribir en Yoast.
                'seo_plugin': st.get('seo_plugin') or ('yoast' if st.get('yoast_version') else False),
                'connector_version': st.get('connector_version'),
                'search_engines_blocked': not st.get('blog_public', True),
            })
            if not rec.seo_plugin:
                rec.message_post(body=self.env._(
                    'No hay Yoast SEO ni Rank Math activo (o el plugin GL SEO Connector es anterior a 1.2.0): '
                    'los títulos, metas y "No indexar" no se podrán editar.'))
        return True

    def _check_seo_plugin(self):
        """Antes de escribir títulos, metas o noindex: hace falta Yoast o Rank Math y un plugin que lo soporte."""
        self.ensure_one()
        if not (self.seo_plugin or self.yoast_version):  # yoast_version: webs conectadas antes de 1.2.0
            raise UserError(self.env._(
                '"%s" no tiene Yoast SEO ni Rank Math detectado. Si usa Rank Math, instala GL SEO Connector 1.2.0 '
                '(Ajustes > SEO > Descargar Plugin) y pulsa "Probar conexión WordPress".', self.name))

    def action_run_audit(self):
        """Pone la auditoría en cola y la ejecuta en segundo plano: con IA tarda minutos y una petición
        web tan larga la corta el servidor sin aviso. Al terminar avisa en el chatter de la web."""
        cron = self.env.ref('gl_seo.ir_cron_gl_seo_queue', raise_if_not_found=False)
        if not cron:  # módulo aún sin actualizar: como antes, dentro del clic
            for rec in self:
                rec._run_cycle()
            return self.action_view_last_audit() if len(self) == 1 else True
        Audit = self.env['gl.seo.audit']
        queued = 0
        for rec in self:
            # Una en cola o en curso de las últimas 3 h bloquea otra; más antigua se da por colgada.
            busy = Audit.search([('website_id', '=', rec.id), ('state', 'in', ('queued', 'running'))])
            stale = busy.filtered(lambda a: a.date < fields.Datetime.now() - timedelta(hours=3))
            stale.write({'state': 'error', 'error_message': self.env._('Se quedó colgada (más de 3 h).')})
            if busy - stale:
                continue
            Audit.create({'website_id': rec.id, 'state': 'queued'})
            queued += 1
        if queued:
            cron._trigger()
        msg = (self.env._('Auditoría en marcha en segundo plano. Puede tardar varios minutos: te aviso en el '
                          'chatter al terminar.') if queued else
               self.env._('Ya hay una auditoría en curso para esta web.'))
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'type': 'info' if queued else 'warning', 'message': msg,
                           'next': {'type': 'ir.actions.client', 'tag': 'reload'}}}

    @api.model
    def _cron_run_queued(self):
        """Auditorías pedidas con "Auditar ahora" (sin ventana horaria: las pidió el usuario)."""
        Cron = self.env['ir.cron']
        queued = self.env['gl.seo.audit'].search([('state', '=', 'queued'), ('website_id', '!=', False)], order='id')
        Cron._commit_progress(remaining=len(queued))
        for audit in queued:
            site = audit.website_id
            # Se marca "En curso" y se guarda ya: si el servidor corta la tarea por tiempo, no se reintenta
            # en bucle (gastando IA); queda "En curso" y a las 3 h se da por colgada.
            audit.write({'state': 'running', 'date': fields.Datetime.now()})
            self.env.cr.commit()  # noqa: B012 - commit explícito en cron, a propósito
            try:
                site._run_cycle(audit=audit)
            except Exception as e:  # noqa: BLE001 - una web no debe frenar a las demás
                self.env.cr.rollback()
                audit.invalidate_recordset(['state'])
                if audit.state == 'cancel':  # la canceló el usuario mientras corría
                    _logger.info('GL SEO: auditoría %s cancelada por el usuario', audit.id)
                else:
                    _logger.exception('GL SEO: fallo auditando %s', site.url)
                    audit.write({'state': 'error', 'error_message': str(e)[:2000]})
                    site.write({'last_error': str(e)[:2000]})
                    site._notify_audit_end(audit)
            if not Cron._commit_progress(1):
                break

    def _notify_audit_end(self, audit):
        """Mensaje en el chatter de la web (notifica a los seguidores) al terminar una auditoría."""
        if audit.state == 'done':
            body = self.env._('✅ Auditoría terminada: puntuación %(score)s/100, %(pages)s páginas, '
                              '%(props)s propuesta(s) pendientes.', score=audit.score, pages=audit.pages_crawled,
                              props=self.env['gl.seo.proposal'].search_count(
                                  [('website_id', '=', self.id), ('state', '=', 'proposed')]))
        else:
            body = self.env._('❌ La auditoría falló: %s', audit.error_message or '')
        self.message_post(body=body, message_type='comment', subtype_xmlid='mail.mt_comment')

    def action_view_last_audit(self):
        self.ensure_one()
        audit = self.audit_ids.sorted('date', reverse=True)[:1]
        return {'type': 'ir.actions.act_window', 'res_model': 'gl.seo.audit', 'res_id': audit.id,
                'view_mode': 'form'} if audit else True

    def action_view_audits(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': self.env._('Auditorías'), 'res_model': 'gl.seo.audit',
                'view_mode': 'list,form', 'domain': [('website_id', '=', self.id)]}

    def action_open_report(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': self.env._('Reporte SEO'),
                'res_model': 'gl.seo.report.wizard', 'view_mode': 'form', 'target': 'new',
                'context': {'default_website_id': self.id}}

    def action_view_proposals(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': self.env._('Propuestas'), 'res_model': 'gl.seo.proposal',
            'view_mode': 'list,form', 'domain': [('website_id', '=', self.id)],
            'context': {'search_default_filter_proposed': 1},
        }

    def action_view_pages(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': self.env._('Páginas'), 'res_model': 'gl.seo.page',
            'view_mode': 'list,form', 'domain': [('website_id', '=', self.id)],
            'context': {'search_default_filter_content': 1},
        }

    # ================================================================ cron
    @api.model
    def _in_audit_window(self):
        """Si puede empezar otra auditoría, en hora del administrador (sin zona configurada, la de Perú)."""
        admin = self.env.ref('base.user_admin', raise_if_not_found=False)
        now = fields.Datetime.now().replace(tzinfo=timezone.utc)
        local = now.astimezone(ZoneInfo((admin and admin.tz) or 'America/Lima')).time()
        return local >= AUDIT_FIRST_START or local < AUDIT_LAST_START

    @api.model
    def _cron_run_audits(self):
        if not self._in_audit_window():
            return
        # Corre una vez al día: lo que vence en las próximas horas entra hoy, no mañana.
        due = self.search([('connection_state', '=', 'ok'),
                           ('next_audit_date', '<=', fields.Datetime.now() + timedelta(hours=12))])
        Cron = self.env['ir.cron']
        Cron._commit_progress(remaining=len(due))
        for site in due:
            if not self._in_audit_window():
                # Las que faltan siguen pendientes para la noche siguiente. Con 0, Odoo no reintenta ya.
                Cron._commit_progress(remaining=0)
                break
            try:
                site._run_cycle()
            except Exception as e:  # noqa: BLE001 - un sitio no debe frenar a los demás
                self.env.cr.rollback()
                _logger.exception('GL SEO: fallo auditando %s', site.url)
                site.write({'last_error': str(e)[:2000],
                            'next_audit_date': fields.Datetime.now() + timedelta(days=1)})
            if not Cron._commit_progress(1):
                break

    @api.model
    def _check_rules_source(self, raise_errors=False):
        """Pregunta a GitHub si cambiaron los archivos de los que salen las reglas adaptadas.

        Guarda la fecha y el informe en parámetros del sistema. Devuelve cuántos archivos cambiaron.
        """
        icp = self.env['ir.config_parameter'].sudo()
        try:
            res = rules_source.check_updates(token=(icp.get_str('gl_seo.github_token') or '').strip() or None)
        except rules_source.RulesSourceError as e:
            if raise_errors:
                raise UserError(str(e))
            _logger.info('GL SEO: comprobación de reglas fallida: %s', e)
            return 0
        icp.set_str('gl_seo.rules_check_date', fields.Datetime.to_string(fields.Datetime.now()))
        icp.set_str('gl_seo.rules_check_result', rules_source.format_report(res))
        return len(res['changed'])

    # ============================================================== ciclo
    def _run_cycle(self, audit=None):
        """Métricas -> rastreo -> reglas -> propuestas IA -> resumen."""
        self.ensure_one()
        t0 = time.time()
        if audit:
            audit.write({'state': 'running', 'date': fields.Datetime.now()})
        else:
            audit = self.env['gl.seo.audit'].create({'website_id': self.id})
        ai = None
        try:
            site = self._crawl_and_store(audit)
            site.update(self._sync_metrics())
            site['ai_policy'] = self.ai_policy
            gsc_rows = site.pop('gsc_rows', None) or []
            site_issues = rules.site_rules(site)
            audit._add_issues(site_issues)
            page_issues = {}
            content = {}
            for page in self.page_ids.filtered(lambda p: p.last_audit_id == audit):
                raw = json.loads(page.raw_data or '{}')
                raw['wp_type'] = page.wp_type
                if page.is_technical:
                    # Las páginas técnicas no cuentan para la puntuación: solo se comprueba que no se indexen.
                    audit._add_issues(rules.technical_rules(raw, page.technical_reason, bool(page.wp_id)), page=page)
                    continue
                iss = rules.page_rules(raw)
                page_issues[page.url] = iss
                if page.status_code == 200:
                    content[page.url] = (page, raw)
            for url, iss in rules.cross_page_rules({u: v[1] for u, v in content.items()}).items():
                page_issues[url] += iss
            for page in self.page_ids.filtered(lambda p: p.url in page_issues):
                audit._add_issues(page_issues[page.url], page=page)
            self._add_gsc_issues(audit, content, gsc_rows)
            try:
                ai = self._get_ai_client()
            except AiError as e:
                audit.message_post(body=self.env._('IA no configurada, solo reglas: %s', str(e)))
            self._generate_proposals(audit, site, ai)
            self._auto_apply(audit)
            if ai and self.ai_page_audit:
                self._ai_audit_pages(self._ai_audit_candidates(audit), audit=audit, ai=ai)
            self._carry_over_issues(audit)
            if ai:
                try:
                    audit.summary = self._make_summary(audit, ai)
                except AiError as e:
                    audit.message_post(body=self.env._('IA no disponible, resumen sin IA: %s', str(e)))
            score = rules.score(site_issues, page_issues)
            if not audit.summary:
                audit.summary = self._rules_summary(audit, score)
            audit.write({
                'state': 'done',
                'score': score,
                'site_data': json.dumps(site, ensure_ascii=False, default=str)[:20000],
                'duration': round(time.time() - t0),
                'tokens_used': ai.tokens_used if ai else 0,
            })
            self._ai_budget_notify(ai, audit)
            if ai and ai.tokens_by_model:
                audit.message_post(body=self.env._('Tokens IA por modelo: %s', ', '.join(
                    '%s: %s' % kv for kv in sorted(ai.tokens_by_model.items()))))
        except (WpError, GoogleError, requests.RequestException) as e:
            audit.write({'state': 'error', 'error_message': str(e)})
            self.last_error = str(e)
        self.next_audit_date = fields.Datetime.now() + timedelta(days=self.audit_interval_days or 7)
        self._notify_audit_end(audit)
        return audit

    # ------------------------------------------------------------ métricas
    def _sync_metrics(self):
        """Lee Google (si está configurado) y guarda una foto. Devuelve datos para las reglas."""
        out = {}
        try:
            g = self._get_google_client()
        except GoogleError as e:
            _logger.info('GL SEO: Google no configurado: %s', e)
            return out
        end = fields.Date.today() - timedelta(days=GSC_DELAY_DAYS)
        start = end - timedelta(days=27)
        vals = {'website_id': self.id, 'date': end}
        if self.gsc_site_url and g.session:
            try:
                vals.update(g.gsc_totals(self.gsc_site_url, start, end))
                by_page = {gsc_insights.url_key(k): v for k, v in g.gsc_by_page(self.gsc_site_url, start, end).items()}
                prev = {gsc_insights.url_key(k): v for k, v in g.gsc_by_page(
                    self.gsc_site_url, start - timedelta(days=28), start - timedelta(days=1)).items()}
                out['gsc_rows'] = g.gsc_query(self.gsc_site_url, start, end, dimensions=['query', 'page'],
                                              row_limit=GSC_QUERY_ROWS)
                queries = gsc_insights.group_by_page(out['gsc_rows'])
                for page in self.page_ids:
                    key = gsc_insights.url_key(page.url)
                    row = by_page.get(key) or {}
                    page.write({
                        'gsc_clicks': row.get('clicks', 0), 'gsc_impressions': row.get('impressions', 0),
                        'gsc_ctr': row.get('ctr', 0) * 100, 'gsc_position': row.get('position', 0),
                        'gsc_clicks_prev': (prev.get(key) or {}).get('clicks', 0),
                        'gsc_queries': json.dumps(queries.get(key, [])[:15], ensure_ascii=False),
                    })
            except GoogleError as e:
                self.message_post(body='Search Console: %s' % e)
        if self.ga4_property_id and g.session:
            try:
                vals.update(g.ga4_totals(self.ga4_property_id, start, end))
            except GoogleError as e:
                self.message_post(body='GA4: %s' % e)
        if self.gtm_account_id and self.gtm_container_id and g.session:
            try:
                out['gtm_tags'] = g.gtm_live_tags(self.gtm_account_id, self.gtm_container_id)
            except GoogleError as e:
                self.message_post(body='Tag Manager: %s' % e)
        try:
            psi = g.pagespeed(self.url)
            out['pagespeed'] = psi
            vals.update({'psi_performance': psi['performance'], 'lcp_ms': psi['lcp_ms'] or 0,
                         'inp_ms': psi['inp_ms'] or 0, 'cls': psi['cls'] or 0})
        except (GoogleError, requests.RequestException) as e:
            _logger.info('GL SEO: PageSpeed falló para %s: %s', self.url, e)
            self.message_post(body='PageSpeed: %s' % str(e)[:500])
        # Una foto por fecha: auditar dos veces el mismo día actualiza la misma fila.
        metric = self.env['gl.seo.metric'].search([('website_id', '=', self.id), ('date', '=', end)], limit=1)
        if metric:
            metric.write(vals)
        else:
            self.env['gl.seo.metric'].create(vals)
        return out

    # ------------------------------------------------------------- rastreo
    def _crawl_and_store(self, audit):
        crawler = Crawler(self.url, max_pages=self.max_pages or 200)
        site = crawler.site_checks()
        urls = crawler.sitemap_urls(site['sitemap_url']) if site.get('sitemap_url') else []
        if self.url not in [u.rstrip('/') for u in urls]:
            urls.insert(0, self.url + '/')
        # Mapa URL -> post de WordPress (para poder editar)
        wp_map = {}
        if self.connection_state == 'ok':
            page_num = 1
            while True:
                batch = self._wp().list_posts(page=page_num)
                for item in batch.get('items', []):
                    wp_map[item['url'].rstrip('/')] = item
                if page_num >= batch.get('pages', 1):
                    break
                page_num += 1
        urls = [u for u in urls if not rules.is_excluded(u, self.exclude_patterns) and not MEDIA_URL.search(u)]
        # Limpieza: imágenes o archivos que una versión anterior guardó como páginas.
        self.page_ids.filtered(lambda p: MEDIA_URL.search(p.url or '') and not p.proposal_ids).unlink()
        Page = self.env['gl.seo.page']
        trust = set()
        for url in urls:
            data = crawler.analyze_page(url)
            if url.rstrip('/') == self.url.rstrip('/'):
                site['home_schema_types'] = data.get('schema_types', [])
                site['home'] = {'lang': data.get('lang'), 'viewport': data.get('viewport')}
            trust.update(data.get('trust_links') or [])
            page = Page.search([('website_id', '=', self.id), ('url', '=', url)], limit=1)
            wp = wp_map.get(url.rstrip('/'), {})
            vals = {
                'website_id': self.id,
                'url': url,
                'last_audit_id': audit.id,
                'last_crawl': fields.Datetime.now(),
                'status_code': data.get('status_code'),
                'title': data.get('title'),
                'meta_description': data.get('meta_description'),
                'h1': ' | '.join(data.get('h1') or []),
                'canonical': data.get('canonical'),
                'word_count': data.get('word_count', 0),
                'img_missing_alt_count': len(data.get('img_missing_alt') or []),
                'schema_types': ', '.join(data.get('schema_types') or []),
                'response_ms': data.get('response_ms'),
                'raw_data': json.dumps(data, ensure_ascii=False),
                'wp_id': wp.get('id') or False,
                'wp_type': wp.get('type') or False,
                'focus_keyword': wp.get('focus_keyword') or False,
                'technical_reason': rules.technical_reason(url, wp.get('special') or '') or False,
                'robots_noindex': 'noindex' in ('%s %s' % (data.get('meta_robots') or '',
                                                           data.get('x_robots_tag') or '')).lower(),
                'yoast_noindex': bool(wp.get('noindex')),
            }
            vals['is_technical'] = bool(vals['technical_reason'])
            new_hash = data.get('content_hash')
            vals['content_changed'] = bool(page and new_hash and page.content_hash != new_hash)
            vals['content_hash'] = new_hash
            if page:
                page.write(vals)
            else:
                Page.create(vals)
        audit.pages_crawled = len(urls)
        site['trust_links'] = sorted(trust)
        return site

    # ---------------------------------------------------------- propuestas
    def _page_in_cooldown(self, page, ptype):
        limit = fields.Datetime.now() - timedelta(days=self.cooldown_days or 30)
        return bool(self.env['gl.seo.proposal'].search_count([
            ('page_id', '=', page.id), ('proposal_type', '=', ptype), '|',
            ('state', 'in', ('proposed', 'approved')),
            '&', ('state', 'in', ('applied', 'reverted', 'rejected')), ('create_date', '>=', limit),
        ]))

    def _generate_proposals(self, audit, site, ai):
        """Propuestas de la auditoría. Sin IA (ai=None) solo crea las deterministas (robots.txt)."""
        Proposal = self.env['gl.seo.proposal']
        biz = self._business_ctx()

        # 0) No indexar páginas técnicas (determinista, sin IA)
        open_noindex = set(Proposal.search([
            ('website_id', '=', self.id), ('proposal_type', '=', 'noindex'),
            ('state', 'in', ('proposed', 'approved', 'applied'))]).mapped('page_id').ids)
        for page in audit.issue_ids.filtered(
                lambda i: i.code in ('technical_indexable', 'technical_in_sitemap') and i.fixable).page_id:
            if page.id in open_noindex or page.yoast_noindex:
                continue
            Proposal.create({
                'website_id': self.id, 'audit_id': audit.id, 'page_id': page.id, 'proposal_type': 'noindex',
                'wp_object_id': page.wp_id, 'target_url': page.url,
                'reason': self.env._('Página técnica (%s): no aporta en Google.', page.technical_reason),
            })

        # 1) Títulos y metas (Yoast o Rank Math) — solo páginas editables, con issues, priorizadas por impresiones
        meta_pages = audit.issue_ids.filtered(lambda i: i.code in META_CODES and i.page_id.wp_id).page_id
        meta_pages = meta_pages.filtered(lambda p: not self._page_in_cooldown(p, 'post_meta')
                                         and not LEGAL_URL.search(p.url or ''))
        meta_pages = meta_pages.sorted(lambda p: (p.gsc_impressions, p.content_changed), reverse=True)
        used_titles = {(t or '').lower() for t in self.page_ids.mapped('title') if t}
        for page in (meta_pages[:self.ai_page_limit] if ai else []):
            raw = json.loads(page.raw_data or '{}')
            page_issues = audit.issue_ids.filtered(lambda i: i.page_id == page)
            ctx = dict(biz, url=page.url, title=page.title, meta_description=page.meta_description,
                       h1=raw.get('h1'), primer_parrafo=raw.get('lead') or raw.get('excerpt', '')[:400],
                       focus_keyword=page.focus_keyword,
                       queries=page._get_queries()[:8],
                       search_console={'clics': page.gsc_clicks, 'impresiones': page.gsc_impressions,
                                       'ctr': page.gsc_ctr, 'posicion': page.gsc_position},
                       titulos_de_otras_paginas=[t for t in self.page_ids.filtered(
                           lambda p: p != page and not p.is_technical).sorted(
                           'gsc_impressions', reverse=True).mapped('title') if t][:15],
                       texto=(raw.get('text_sample') or raw.get('excerpt') or '')[:1500],
                       problemas=page_issues.mapped('message'))
            source = ' '.join([ctx['texto'], ctx['primer_parrafo'] or '', biz.get('negocio') or ''])
            try:
                res = ai.page_meta(ctx)
                # La IA cuenta mal y a veces inventa: se comprueba aquí y, si falla algo, se le pide corregir
                # una vez. Lo que siga mal sale como aviso "Revisar" en la propuesta.
                fix = self._meta_check(res.get('seo_title'), res.get('meta_description'), source)
                if fix:
                    res2 = ai.page_meta(dict(ctx, correccion='; '.join(fix)))
                    if res2.get('seo_title') or res2.get('meta_description'):
                        res = res2
            except AiError as e:
                _logger.warning('GL SEO: IA falló en %s: %s', page.url, e)
                continue
            res['_source'] = source
            if self._create_meta_proposal(page, audit, res, used_titles):
                used_titles.add((res.get('seo_title') or '').strip().lower())

        # 2) Alt de imágenes (biblioteca de medios)
        if ai and audit.issue_ids.filtered(lambda i: i.code == 'img_alt') and self.connection_state == 'ok':
            media = self._wp().list_media(per_page=self.ai_image_limit or 20, missing_alt=True).get('items', [])
            pending = set(Proposal.search([('website_id', '=', self.id), ('proposal_type', '=', 'image_alt'),
                                           ('state', 'in', ('proposed', 'approved'))]).mapped('wp_object_id'))
            for m in media:
                if m['id'] in pending:
                    continue
                img = None
                if ai.send_images:
                    try:
                        r = requests.get(m.get('thumb_url') or m['url'], timeout=20)
                        img = r.content if r.ok and len(r.content) < 4_000_000 else None
                    except requests.RequestException:
                        img = None
                ctx = dict(biz, archivo=m.get('filename'), titulo=m.get('title'),
                           usada_en=m.get('parent_title'))
                try:
                    res = ai.image_alt(ctx, image_bytes=img)
                except AiError:
                    continue
                if res.get('alt'):
                    Proposal.create({
                        'website_id': self.id, 'audit_id': audit.id, 'proposal_type': 'image_alt',
                        'wp_object_id': m['id'], 'target_url': m['url'],
                        'old_alt': m.get('alt') or '', 'new_alt': res['alt'][:200],
                    })

        # 3) robots.txt: política IA + sitemap (determinista, sin IA)
        codes = set(audit.issue_ids.mapped('code'))
        fix_codes = set(audit.issue_ids.filtered('fixable').mapped('code'))
        limit = fields.Datetime.now() - timedelta(days=self.cooldown_days or 30)

        def open_site(ptype):
            return Proposal.search_count([
                ('website_id', '=', self.id), ('proposal_type', '=', ptype), '|',
                ('state', 'in', ('proposed', 'approved')), ('create_date', '>=', limit)])
        if self.connection_state == 'ok' and fix_codes & ROBOTS_CODES \
                and self.ai_policy != 'unmanaged' and not open_site('robots'):
            current = self._wp().get_robots()
            extra = current.get('extra_rules') or ''
            if site.get('sitemap_url') and 'sitemap:' not in extra.lower() and 'robots_no_sitemap' in codes:
                extra = (extra + '\nSitemap: %s' % site['sitemap_url']).strip()
            Proposal.create({
                'website_id': self.id, 'audit_id': audit.id, 'proposal_type': 'robots',
                'target_url': self.url + '/robots.txt',
                'old_content': current.get('extra_rules') or '', 'new_content': extra,
                'old_ai_policy': current.get('ai_policy') or 'unmanaged', 'new_ai_policy': self.ai_policy,
                'reason': 'Definir política de bots de IA y declarar sitemap.',
            })

        # 4) llms.txt
        if ai and self.connection_state == 'ok' and 'llms_missing' in codes and not open_site('llms'):
            key_pages = self.page_ids.filtered(lambda p: p.status_code == 200 and not p.is_technical).sorted(
                'gsc_impressions', reverse=True)[:25]
            ctx = dict(biz, url=self.url,
                       paginas=[{'url': p.url, 'titulo': p.title, 'descripcion': (p.meta_description or '')[:140]}
                                for p in key_pages])
            try:
                res = ai.llms_txt(ctx)
            except AiError:
                res = {}
            if res.get('content'):
                Proposal.create({
                    'website_id': self.id, 'audit_id': audit.id, 'proposal_type': 'llms',
                    'target_url': self.url + '/llms.txt',
                    'old_content': (self._wp().get_llms() or {}).get('content') or '',
                    'new_content': res['content'],
                })

    def _create_meta_proposal(self, page, audit, res, used_titles=None):
        """Propuesta de título/meta a partir de la respuesta de la IA. Devuelve la propuesta o False."""
        new_title = (res.get('seo_title') or '').strip()
        new_desc = (res.get('meta_description') or '').strip()
        if not page.wp_id or (not new_title and not new_desc):
            return False
        if new_title == (page.title or '') and new_desc == (page.meta_description or ''):
            return False
        if used_titles is None:
            used_titles = {(t or '').lower() for t in self.page_ids.filtered(lambda p: p != page).mapped('title') if t}
        if new_title and new_title != (page.title or '') and new_title.lower() in used_titles:
            _logger.info('GL SEO: título duplicado descartado para %s: %s', page.url, new_title)
            return False
        return self.env['gl.seo.proposal'].create({
            'website_id': self.id, 'audit_id': audit.id, 'page_id': page.id,
            'proposal_type': 'post_meta', 'wp_object_id': page.wp_id,
            'old_seo_title': page.title, 'new_seo_title': new_title or page.title,
            'old_meta_description': page.meta_description,
            'new_meta_description': new_desc or page.meta_description,
            'old_focus_keyword': page.focus_keyword, 'new_focus_keyword': res.get('focus_keyword'),
            'reason': self._meta_reason(res.get('reason') or res.get('meta_reason'), new_title, new_desc,
                                        res.get('_source')),
            'clicks_before': page.gsc_clicks, 'impressions_before': page.gsc_impressions,
            'position_before': page.gsc_position,
        })

    def _meta_check(self, title, desc, source=None):
        """Fallos comprobables del título/meta de la IA. Devuelve frases para pedirle la corrección."""
        title, desc = (title or '').strip(), (desc or '').strip()
        out = []
        if len(title) > TITLE_MAX:
            out.append('el título ("%s") tiene %s caracteres: déjalo en %s o menos' % (title, len(title), TITLE_MAX))
        if len(desc) > DESC_MAX:
            out.append('la meta description tiene %s caracteres: déjala en %s o menos' % (len(desc), DESC_MAX))
        brand = (self.name or '').strip()
        if brand and len(brand) >= 3:
            found = re.findall(re.escape(brand), title, re.I)
            if len(found) > 1:
                out.append('la marca "%s" aparece %s veces en el título: déjala una sola vez' % (brand, len(found)))
            if any(f != brand for f in found):
                out.append('escribe la marca exactamente como "%s"' % brand)
        if source is not None:
            folded = gsc_insights._fold(source)
            proposed = gsc_insights._fold(desc + ' ' + title)
            for label, claim in CLAIM_TERMS:
                if re.search(claim, proposed) and not re.search(claim, folded):
                    out.append('afirma "%s", que no aparece en la página: quítalo' % label)
        return out

    def _meta_reason(self, reason, title, desc, source=None):
        # La IA a veces dice "58 caracteres" sin acertar: esas cuentas se quitan, las reales están en la ficha.
        reason = re.sub(r'\s*\(?(con |de |a |cumpliendo con )?\d+ caracteres\)?', '', reason or '')
        reason = re.sub(r'\s*,\s*([.;])', r'\1', reason)
        hits = slop_hits('%s %s' % (title or '', desc or ''))
        if hits:
            reason = '%s\n%s' % (reason, self.env._('Revisar: contiene expresiones genéricas (%s).', ', '.join(hits)))
        for problem in self._meta_check(title, desc, source):
            reason = '%s\n%s' % (reason, self.env._('Revisar: %s.', problem))
        return reason.strip()

    # ------------------------------------------------------ análisis IA
    FIX_FIELDS = ('fix_type', 'fix_summary', 'fix_where', 'fix_steps', 'fix_content', 'fix_code', 'fix_missing',
                  'fix_date')

    def _carry_over_issues(self, audit):
        """Lo de la auditoría anterior que sigue valiendo pasa a la nueva:
        - hallazgos IA de páginas que esta vez no se volvieron a analizar (sin cambios o en espera);
        - soluciones ya pedidas a la IA, si el mismo problema sigue en la misma página."""
        prev = self.audit_ids.filtered(lambda a: a.state == 'done' and a.id != audit.id and a.date <= audit.date)
        prev = prev.sorted('date', reverse=True)[:1]
        if not prev:
            return
        Issue = self.env['gl.seo.issue']
        fix_fields = self.FIX_FIELDS
        analyzed = set(audit.issue_ids.filtered(lambda i: i.source == 'ai').page_id.ids)
        alive = set(self.page_ids.filtered(lambda p: p.last_audit_id == audit).ids)
        vals = []
        for old in prev.issue_ids.filtered(lambda i: i.source == 'ai' and i.page_id):
            page = old.page_id
            if page.id in analyzed or page.id not in alive or (page.ai_audit_date and page.ai_audit_date >= audit.date):
                continue
            v = {f: old[f] for f in ('page_id', 'code', 'severity', 'message', 'recommendation', 'fixable', 'source')}
            v.update({f: old[f] for f in fix_fields}, audit_id=audit.id, page_id=page.id)
            vals.append(v)
        if vals:
            Issue.create(vals)
        # Soluciones: mismo código y misma página (o ambos sin página)
        solved = {(i.page_id.id, i.code): i for i in prev.issue_ids if i.fix_date or i.fix_done}
        for new in audit.issue_ids.filtered(lambda i: not i.fix_date):
            old = solved.get((new.page_id.id, new.code))
            if not old or (old.source == 'ai' and old.message != new.message):
                continue
            vals = {f: old[f] for f in fix_fields} if old.fix_date else {}
            if old.fix_done:  # lo marcaron como resuelto, pero la auditoría lo vuelve a encontrar
                vals['recommendation'] = self.env._('Se marcó como resuelto, pero sigue apareciendo. %s',
                                                    new.recommendation or '').strip()
            if vals:
                new.write(vals)

    def _ai_audit_candidates(self, audit):
        """Páginas principales de contenido que toca analizar con IA en esta auditoría."""
        limit = fields.Datetime.now() - timedelta(days=self.cooldown_days or 30)
        pages = self.page_ids.filtered(lambda p: p.last_audit_id == audit and not p.is_technical
                                       and p.status_code == 200 and not p.robots_noindex)
        pages = pages.filtered(lambda p: not LEGAL_URL.search(p.url or ''))
        pages = pages.filtered(lambda p: not p.ai_audit_date or p.ai_audit_date < limit
                               or p.ai_audited_hash != p.content_hash)
        pages = pages.sorted(lambda p: (p.gsc_impressions, p.gsc_clicks, p.word_count), reverse=True)
        return pages[:self.ai_audit_page_limit or 10]

    def _ai_audit_pages(self, pages, audit=None, ai=None):
        """Análisis IA página a página (modelo potente). Los hallazgos se guardan como problemas de origen IA."""
        self.ensure_one()
        audit = audit or self.audit_ids.filtered(lambda a: a.state == 'done').sorted('date', reverse=True)[:1]
        if not audit:
            raise UserError(self.env._('Audita la web antes de analizar páginas con IA.'))
        if ai is None:
            try:
                ai = self._get_ai_client()
            except AiError as e:
                raise UserError(str(e))
        biz = self._business_ctx()
        done = 0
        for page in pages:
            if page.is_technical:
                continue
            ctx = self._page_audit_ctx(page, audit, biz)
            try:
                res = ai.page_audit(ctx)
            except AiError as e:
                _logger.warning('GL SEO: análisis IA falló en %s: %s', page.url, e)
                continue
            self._apply_page_audit(page, audit, res)
            done += 1
        if done:
            audit.message_post(body=self.env._('Análisis IA de %s página(s).', done))
        if ai.budget_hit and not done:
            raise UserError(ai.budget_hit)
        return done

    def _add_gsc_issues(self, audit, content, gsc_rows):
        """Oportunidades de Search Console por página (no restan puntuación: son mejoras, no errores)."""
        if not self.gsc_site_url:
            return
        # Las búsquedas de marca (el nombre del dominio) no cuentan como canibalización.
        host = re.sub(r'^https?://(www\.)?', '', self.url or '').split('/')[0].split('.')[0]
        brand = [gsc_insights._fold(host.replace('-', ' '))] if len(host) >= 3 else []
        cannibal = gsc_insights.cannibalization(gsc_rows, brand_terms=brand) if gsc_rows else {}
        for url, (page, raw) in content.items():
            if page.robots_noindex:
                continue
            found = gsc_insights.page_insights(
                {'title': page.title, 'lead': raw.get('lead') or raw.get('excerpt', '')[:400],
                 'meta_description': page.meta_description, 'clicks': page.gsc_clicks,
                 'impressions': page.gsc_impressions, 'ctr': (page.gsc_ctr or 0) / 100.0,
                 'position': page.gsc_position},
                page._get_queries(), prev_clicks=page.gsc_clicks_prev,
                cannibal=cannibal.get(gsc_insights.url_key(url)))
            if found:
                # Solo se automatizan los cambios de título/meta en páginas editables de WordPress.
                for i in found:
                    i['fixable'] = i['fixable'] and bool(page.wp_id)
                audit._add_issues(found, page=page, source='gsc')

    def _page_audit_ctx(self, page, audit, biz=None, with_meta=False):
        """Contexto que recibe la IA para analizar una página (API o modo manual)."""
        biz = biz if biz is not None else self._business_ctx()
        raw = json.loads(page.raw_data or '{}')
        queries = page._get_queries()
        ctx = dict(biz, url=page.url, titulo=page.title, meta_description=page.meta_description,
                   h1=raw.get('h1'), h2=raw.get('h2') or [], palabras=page.word_count,
                   encabezados=[{'nivel': lv, 'texto': tx, 'tema': tpl}
                                for lv, tx, tpl in (raw.get('headings') or [])][:60],
                   enlaces_internos=raw.get('internal_links'), imagenes_sin_alt=page.img_missing_alt_count,
                   schema=raw.get('schema_types') or [],
                   texto=(raw.get('text_sample') or raw.get('excerpt') or '')[:4000],
                   search_console={'clics': page.gsc_clicks, 'impresiones': page.gsc_impressions,
                                   'ctr': page.gsc_ctr, 'posicion': page.gsc_position, 'busquedas': queries},
                   primer_parrafo=raw.get('lead') or '',
                   problemas_detectados_por_reglas=[i.message for i in audit.issue_ids
                                                    if i.page_id == page and i.source in ('rules', 'gsc')])
        if with_meta:
            ctx.update(focus_keyword=page.focus_keyword, titulos_de_otras_paginas=[
                t for t in self.page_ids.filtered(lambda p: p != page and not p.is_technical).sorted(
                    'gsc_impressions', reverse=True).mapped('title') if t][:15])
        return ctx

    def _apply_page_audit(self, page, audit, res):
        """Guarda el análisis IA de una página: problemas, nota, resumen y encabezados recomendados."""
        Issue = self.env['gl.seo.issue']
        Issue.search([('audit_id', '=', audit.id), ('page_id', '=', page.id), ('source', '=', 'ai')]).unlink()
        issues = []
        for it in (res.get('issues') or [])[:8]:
            if not isinstance(it, dict) or not it.get('message'):
                continue
            severity = it.get('severity') if it.get('severity') in ('critical', 'high', 'medium', 'low') \
                else 'medium'
            category = re.sub(r'[^a-z_]', '', str(it.get('category') or 'general').lower())[:30] or 'general'
            issues.append({'code': 'ai_%s' % category, 'severity': severity,
                           'message': str(it['message'])[:250],
                           'recommendation': str(it.get('recommendation') or '')[:500]})
        audit._add_issues(issues, page=page, source='ai')
        try:
            score = max(0, min(100, int(res.get('score') or 0)))
        except (TypeError, ValueError):
            score = 0
        page.write({'ai_score': score, 'ai_summary': res.get('summary') or '',
                    'ai_headings': self._format_ai_headings(res.get('headings')),
                    'ai_audit_date': fields.Datetime.now(), 'ai_audited_hash': page.content_hash})

    def _format_ai_headings(self, headings):
        """Lista de la IA -> texto con sangría, marcando qué cambia respecto a lo actual."""
        lines = []
        for h in (headings or [])[:20]:
            if not isinstance(h, dict) or not h.get('text'):
                continue
            try:
                level = min(6, max(1, int(h.get('level') or 2)))
            except (TypeError, ValueError):
                level = 2
            text, current = str(h['text'])[:150], str(h.get('current') or '')[:150]
            if not current:
                note = self.env._('   ← nuevo')
            elif current.strip().lower() != text.strip().lower():
                note = self.env._('   ← antes: "%s"', current)
            else:
                note = ''
            lines.append('%sH%s  %s%s' % ('    ' * (level - 1), level, text, note))
        return '\n'.join(lines) or False

    def _auto_apply(self, audit):
        props = audit.proposal_ids.filtered(lambda p: p.state == 'proposed' and (
            (p.proposal_type == 'image_alt' and self.auto_apply_alt) or
            (p.proposal_type == 'post_meta' and self.auto_apply_meta)))
        for p in props:
            p.state = 'approved'
            p.action_apply()

    def _rules_summary(self, audit, score):
        """Resumen sin IA: lo más grave agrupado por tipo de problema."""
        _ = self.env._
        issues = audit.issue_ids
        lines = [_('Puntuación %(score)s/100 · %(pages)s páginas · %(crit)s críticos · %(high)s altos.',
                   score=score, pages=audit.pages_crawled, crit=audit.critical_count, high=audit.high_count)]
        groups = {}
        for i in issues.filtered(lambda i: i.source == 'rules'):
            g = groups.setdefault(i.code, {'code': i.code, 'sev': i.severity, 'n': 0, 'msg': i.message,
                                           'site': not i.page_id})
            g['n'] += 1
        top = sorted(groups.values(), key=lambda g: (-rules.SEVERITY_WEIGHT[g['sev']], -g['n']))[:6]
        if top:
            lines.append(_('Lo más importante:'))
            sev = dict(self.env['gl.seo.issue']._fields['severity'].selection)
            for g in top:
                text = g['msg'] if g['site'] or g['n'] == 1 else _(
                    '%(label)s: %(n)s páginas', label=rules.LABELS.get(g['code'], g['msg']), n=g['n'])
                lines.append('- [%s] %s' % (sev.get(g['sev'], g['sev']), text))
        gsc = issues.filtered(lambda i: i.source == 'gsc')
        if gsc:
            lines.append(_('- Search Console: %s oportunidades (filtra por origen "Search Console").', len(gsc)))
        elif not self.gsc_site_url:
            lines.append(_('- Sin Search Console: configura la propiedad para ver oportunidades de búsqueda.'))
        pending = audit.proposal_ids.filtered(lambda p: p.state == 'proposed')
        if pending:
            lines.append(_('- %s propuesta(s) esperando aprobación.', len(pending)))
        return '\n'.join(lines)

    def _make_summary(self, audit, ai):
        prev = self.audit_ids.filtered(lambda a: a.state == 'done' and a.id != audit.id).sorted(
            'date', reverse=True)[:1]
        metrics = self.metric_ids.sorted('date', reverse=True)[:2]
        counts = {}
        for i in audit.issue_ids:
            key = '%s|%s|%s' % (i.severity, i.code, i.message if not i.page_id else '')
            counts[key] = counts.get(key, 0) + 1
        top = sorted(counts.items(), key=lambda kv: (rules.SEVERITY_WEIGHT[kv[0].split('|')[0]], kv[1]),
                     reverse=True)[:20]
        ctx = {
            'web': self.name,
            'puntuacion_anterior': prev.score if prev else None,
            'paginas': audit.pages_crawled,
            'problemas': [{'severidad': k.split('|')[0], 'codigo': k.split('|')[1],
                           'detalle': k.split('|')[2], 'paginas': n} for k, n in top],
            'metricas': [{'fecha': str(m.date), 'clics': m.clicks, 'impresiones': m.impressions,
                          'posicion': round(m.position, 1), 'sesiones_organicas': m.organic_sessions,
                          'lcp_ms': m.lcp_ms} for m in metrics],
            'propuestas_nuevas': len(audit.proposal_ids),
        }
        return ai.audit_summary(ctx).get('summary') or ''

    # ------------------------------------------------------------- impacto
    @api.model
    def _cron_measure_impact(self):
        """Compara GSC 28 días antes vs 28 días después de aplicar cada cambio de metas."""
        limit = fields.Datetime.now() - timedelta(days=28 + GSC_DELAY_DAYS)
        props = self.env['gl.seo.proposal'].search([
            ('state', '=', 'applied'), ('impact_measured', '=', False), ('proposal_type', '=', 'post_meta'),
            ('applied_date', '<=', limit)], limit=200)
        try:
            g = self._get_google_client()
        except GoogleError:
            return
        for p in props:
            site = p.website_id
            if not site.gsc_site_url or not p.page_id:
                p.impact_measured = True
                continue
            applied = p.applied_date.date()
            filt = [{'dimension': 'page', 'operator': 'equals', 'expression': p.page_id.url}]
            try:
                before = g.gsc_query(site.gsc_site_url, applied - timedelta(days=28), applied - timedelta(days=1),
                                     filters=filt)
                after = g.gsc_query(site.gsc_site_url, applied + timedelta(days=1), applied + timedelta(days=28),
                                    filters=filt)
            except GoogleError as e:
                _logger.info('GL SEO: impacto no medido para %s: %s', p.id, e)
                continue
            b = before[0] if before else {}
            a = after[0] if after else {}
            p.write({
                'clicks_before': b.get('clicks', 0), 'impressions_before': b.get('impressions', 0),
                'position_before': b.get('position', 0),
                'clicks_after': a.get('clicks', 0), 'impressions_after': a.get('impressions', 0),
                'position_after': a.get('position', 0), 'impact_measured': True,
            })
