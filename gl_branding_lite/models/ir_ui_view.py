# -*- coding: utf-8 -*-

from odoo import api, models


CONFIG_PARAM_WEB_WINDOW_TITLE = "web.base.title"
CONFIG_PARAM_WEB_FAVICON = "gl_branding_lite.web_favicon"


class IrUiView(models.Model):
    _inherit = "ir.ui.view"

    @api.model
    def _get_branding_favicon_url(self):
        favicon = self.env["ir.config_parameter"].sudo().get_str(CONFIG_PARAM_WEB_FAVICON)
        return f"data:image/png;base64,{favicon}" if favicon else False

    @api.model
    def _render_template(self, template, values=None):
        if template in ("web.login", "web.webclient_bootstrap"):
            values = dict(values or {})
            values["title"] = (
                self.env["ir.config_parameter"]
                .sudo()
                .get_str(CONFIG_PARAM_WEB_WINDOW_TITLE, "")
            )
        return super()._render_template(template, values)
