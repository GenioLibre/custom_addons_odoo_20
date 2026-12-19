# -*- coding: utf-8 -*-
from odoo import fields, models
from odoo.exceptions import UserError

from ..services.ai_client import AiError

MANAGER = 'gl_seo.group_gl_seo_manager'


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    gl_seo_ai_base_url = fields.Char(
        string='URL servidor IA', config_parameter='gl_seo.ai_base_url',
        help='Endpoint OpenAI-compatible. Ollama: http://IP:11434 — vLLM: http://IP:8000. '
             'Vacío = sin IA: la auditoría solo aplica reglas.', groups=MANAGER)
    gl_seo_ai_model = fields.Char(
        string='Modelo de texto', config_parameter='gl_seo.ai_model', default='qwen3:32b',
        help='Nombre exacto del modelo (ollama list).', groups=MANAGER)
    gl_seo_ai_vision_model = fields.Char(
        string='Modelo de visión (alt de imágenes)', config_parameter='gl_seo.ai_vision_model',
        help='Opcional. Ej: qwen3-vl:32b. Si está vacío, el alt se deduce del contexto de la página.',
        groups=MANAGER)
    gl_seo_ai_api_key = fields.Char(string='API key IA', config_parameter='gl_seo.ai_api_key', groups=MANAGER)
    gl_seo_google_sa_json = fields.Char(
        string='JSON cuenta de servicio Google', config_parameter='gl_seo.google_sa_json', groups=MANAGER,
        help='Contenido completo del archivo JSON de la cuenta de servicio (solo lectura).')
    gl_seo_psi_api_key = fields.Char(string='API key PageSpeed Insights', config_parameter='gl_seo.psi_api_key',
                                     groups=MANAGER)

    def action_gl_seo_download_plugin(self):
        return {'type': 'ir.actions.act_url', 'url': '/gl_seo/plugin/download', 'target': 'download'}

    def action_gl_seo_test_ai(self):
        self.ensure_one()
        self.set_values()
        try:
            self.env['gl.seo.website']._get_ai_client().ping()
        except AiError as e:
            raise UserError(str(e))
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'type': 'success', 'message': self.env._('Servidor de IA conectado.')},
        }
