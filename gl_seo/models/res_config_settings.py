# -*- coding: utf-8 -*-
from odoo import fields, models
from odoo.exceptions import UserError

from ..services.ai_client import AiError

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
            models_ok = self.env['gl.seo.website']._get_ai_client().ping()
        except AiError as e:
            raise UserError(str(e))
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'type': 'success',
                       'message': self.env._('IA conectada. Modelos que respondieron: %s', ', '.join(models_ok))},
        }
