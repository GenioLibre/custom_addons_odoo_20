# -*- coding: utf-8 -*-
from odoo import fields, models
from odoo.exceptions import UserError

from ..services import rules_source
from ..services.ai_client import AiError
from ..services.google_client import GoogleClient, GoogleError

MANAGER = 'gl_seo.group_gl_seo_manager'


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    gl_seo_ai_base_url = fields.Char(
        string='URL servidor IA', config_parameter='gl_seo.ai_base_url',
        help='Endpoint OpenAI-compatible. ChatGPT: https://api.openai.com — Ollama: http://IP:11434. '
             'Vacío = sin IA: la auditoría solo aplica reglas.', groups=MANAGER)
    gl_seo_ai_model = fields.Char(
        string='Modelo potente', config_parameter='gl_seo.ai_model',
        help='Analiza y propone: títulos y metas, y el resumen de la auditoría.', groups=MANAGER)
    gl_seo_ai_cheap_model = fields.Char(
        string='Modelo económico', config_parameter='gl_seo.ai_cheap_model',
        help='Tareas mecánicas: alt de imágenes y llms.txt. Vacío = usa el modelo potente.', groups=MANAGER)
    gl_seo_ai_send_images = fields.Boolean(
        string='Enviar imágenes al modelo económico', config_parameter='gl_seo.ai_send_images',
        help='El alt se escribe viendo la imagen (el modelo debe aceptar imágenes). '
             'Si no, se deduce del nombre del archivo y la página.', groups=MANAGER)
    gl_seo_ai_daily_neurons = fields.Integer(
        string='Límite diario de neuronas', config_parameter='gl_seo.ai_daily_neurons', default=10000,
        groups=MANAGER,
        help='Solo Cloudflare Workers AI. 10 000 = solo lo gratis. Al llegar al límite la IA se detiene hasta '
             'las 00:00 UTC y avisa en el chatter de la web. Para pagar el exceso (plan Workers Paid), súbelo. '
             'Vacío o 0 = 10 000.')
    gl_seo_ai_neurons_today = fields.Char(string='Usado hoy (estimado)', compute='_compute_gl_seo_neurons',
                                          groups=MANAGER)
    gl_seo_manual_ai = fields.Boolean(
        string='Habilitar copiar prompts', config_parameter='gl_seo.manual_ai', groups=MANAGER,
        help='Muestra en cada página la pestaña "IA manual": genera el prompt para pegarlo en un chat '
             '(ChatGPT, DeepSeek...) y procesa la respuesta, sin usar la API.')
    gl_seo_ai_api_key = fields.Char(string='API key IA', config_parameter='gl_seo.ai_api_key', groups=MANAGER)
    gl_seo_google_sa_json = fields.Char(
        string='JSON cuenta de servicio Google', config_parameter='gl_seo.google_sa_json', groups=MANAGER,
        help='Contenido completo del archivo JSON de la cuenta de servicio (solo lectura).')
    gl_seo_psi_api_key = fields.Char(string='API key PageSpeed Insights', config_parameter='gl_seo.psi_api_key',
                                     groups=MANAGER)

    gl_seo_github_token = fields.Char(
        string='Token de GitHub', config_parameter='gl_seo.github_token', groups=MANAGER,
        help='Opcional. Sin token GitHub permite 60 consultas por hora por IP; con token, 5000. '
             'Basta un token fine-grained sin permisos (solo lectura de repos públicos).')
    gl_seo_rules_version = fields.Char(string='Versión de las reglas', compute='_compute_gl_seo_rules',
                                       groups=MANAGER)
    gl_seo_rules_check_date = fields.Char(string='Última comprobación', compute='_compute_gl_seo_rules',
                                          groups=MANAGER)
    gl_seo_rules_check_result = fields.Text(string='Resultado', compute='_compute_gl_seo_rules', groups=MANAGER)

    def _compute_gl_seo_neurons(self):
        Website = self.env['gl.seo.website']
        for rec in self:
            used, limit = Website._ai_neurons_today(), Website._ai_neurons_limit()
            rec.gl_seo_ai_neurons_today = '%s / %s neuronas (%s%%)' % (
                f'{used:,.0f}'.replace(',', '.'), f'{limit:,}'.replace(',', '.'), round(100 * used / limit))

    def _compute_gl_seo_rules(self):
        icp = self.env['ir.config_parameter'].sudo()
        for rec in self:
            rec.gl_seo_rules_version = rules_source.version_label()
            rec.gl_seo_rules_check_date = icp.get_str('gl_seo.rules_check_date') or self.env._('Nunca')
            rec.gl_seo_rules_check_result = icp.get_str('gl_seo.rules_check_result') or False

    def action_gl_seo_check_rules(self):
        self.ensure_one()
        # El botón no guarda los ajustes: el token escrito se usa igual.
        icp = self.env['ir.config_parameter'].sudo()
        if (self.gl_seo_github_token or '') != (icp.get_str('gl_seo.github_token') or ''):
            icp.set_str('gl_seo.github_token', self.gl_seo_github_token or '')
        changed = self.env['gl.seo.website']._check_rules_source(raise_errors=True)
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'type': 'warning' if changed else 'success', 'sticky': bool(changed),
                       'message': self.env._('%s archivo(s) de origen cambiaron: revisa el detalle en Ajustes.',
                                             changed) if changed else
                       self.env._('Las reglas están al día con el proyecto original.'),
                       'next': {'type': 'ir.actions.client', 'tag': 'reload'}},
        }

    def action_gl_seo_download_plugin(self):
        return {'type': 'ir.actions.act_url', 'url': '/gl_seo/plugin/download', 'target': 'download'}

    def action_gl_seo_test_google(self):
        """Prueba la cuenta de servicio (lista sus propiedades de Search Console) y la key de PageSpeed."""
        self.ensure_one()
        self.set_values()
        icp = self.env['ir.config_parameter'].sudo()
        lines, ok = [], True
        sa_json, psi_key = icp.get_str('gl_seo.google_sa_json'), icp.get_str('gl_seo.psi_api_key')
        if sa_json:
            try:
                client = GoogleClient(sa_json)
                sites = client.gsc_sites()
                lines.append(self.env._('✅ Cuenta de servicio %(email)s: acceso a %(n)s propiedad(es) de Search '
                                        'Console%(list)s.', email=client.email, n=len(sites),
                                        list=(': ' + ', '.join(sites[:5])) if sites else ''))
                if not sites:
                    lines.append(self.env._('   Añade ese email como usuario en Search Console > Ajustes > '
                                            'Usuarios y permisos.'))
            except GoogleError as e:
                ok = False
                lines.append(self.env._('❌ Cuenta de servicio: %s', str(e)))
        else:
            lines.append(self.env._('— Cuenta de servicio: sin configurar.'))
        if psi_key:
            try:
                score = GoogleClient(psi_api_key=psi_key).check_psi_key()
                lines.append(self.env._('✅ PageSpeed: la API key funciona (prueba en example.com: %s/100).', score))
            except GoogleError as e:
                ok = False
                lines.append(self.env._('❌ PageSpeed: %s', str(e)))
        else:
            lines.append(self.env._('— PageSpeed: sin API key.'))
        if not ok:
            raise UserError('\n'.join(lines))  # el diálogo respeta los saltos de línea
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'type': 'success', 'sticky': True, 'message': ' | '.join(l.strip() for l in lines)},
        }

    def action_gl_seo_test_ai(self):
        self.ensure_one()
        self.set_values()
        try:
            models_ok = self.env['gl.seo.website']._get_ai_client().ping()
        except AiError as e:
            raise UserError(str(e))
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'type': 'success',
                       'message': self.env._('IA conectada. Modelos que respondieron: %s', ', '.join(models_ok))},
        }
