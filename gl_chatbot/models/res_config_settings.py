from odoo import fields, models

class ResConfigSettings(models.TransientModel):
    """Inherits the model res.config.settings to add the field"""
    _inherit = 'res.config.settings'

    whatsapp_verify_token = fields.Char(string='Token de verificación', config_parameter='whatsapp.verify_token')
    whatsapp_token_api = fields.Char(string='Token API (envío)', config_parameter='whatsapp.token_api')
    whatsapp_app_secret = fields.Char(string='Secreto de la app de Meta', config_parameter='whatsapp.app_secret')
    whatsapp_phone_number_id = fields.Char(
        string='ID del número de WhatsApp', config_parameter='whatsapp.phone_number_id',
    )
    whatsapp_graph_version = fields.Char(string='Versión de Meta Graph API', config_parameter='whatsapp.graph_version')
    openai_api_key = fields.Char(string='Clave API de OpenAI', config_parameter='openai.api_key')
    whatsapp_redirect_uri = fields.Char(string='Redirect URI', config_parameter='whatsapp.redirect_uri')

    is_show_product_image_in_sale_report = fields.Boolean(
        string="Mostrar imagen del producto",
        config_parameter='sale_product_image.is_show_product_image_in_sale_report',
        help='Mostrar producto en el reporte de cotización')
