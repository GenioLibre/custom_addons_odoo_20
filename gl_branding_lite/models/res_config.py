# -*- coding: utf-8 -*-

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.image import image_process
from odoo.tools.binary import BinaryBytes

from .ir_ui_view import CONFIG_PARAM_WEB_FAVICON, CONFIG_PARAM_WEB_WINDOW_TITLE


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    web_window_title = fields.Char(
        string="Window Title",
        config_parameter=CONFIG_PARAM_WEB_WINDOW_TITLE,
        help="Título personalizado que se muestra en la pestaña del navegador.",
    )

    web_favicon = fields.Binary(
        string="Favicon",
        attachment=False,
    )

    @api.model
    def get_values(self):
        values = super().get_values()
        values["web_favicon"] = (
            self.env["ir.config_parameter"].sudo().get_str(CONFIG_PARAM_WEB_FAVICON) or False
        )
        return values

    def set_values(self):
        self.ensure_one()
        favicon = self.web_favicon
        if favicon:
            if favicon.mimetype not in ("image/png", "image/jpeg", "image/vnd.microsoft.icon"):
                raise ValidationError(self.env._("Elige una imagen PNG, JPG o ICO para el favicon."))
            favicon = BinaryBytes(
                image_process(favicon, size=(64, 64), verify_resolution=True, output_format="PNG")
            ).to_base64()
        super().set_values()
        self.env["ir.config_parameter"].sudo().set_str(CONFIG_PARAM_WEB_FAVICON, favicon or None)
