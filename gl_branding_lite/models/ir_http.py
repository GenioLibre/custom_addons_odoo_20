# -*- coding: utf-8 -*-

from odoo import api, models


class IrHttp(models.AbstractModel):
    _inherit = "ir.http"

    def session_info(self):
        info = super().session_info()
        info["gl_brand_name"] = self.env["ir.ui.view"]._get_branding_title()
        return info

    @api.model
    def get_frontend_session_info(self):
        info = super().get_frontend_session_info()
        info["gl_brand_name"] = self.env["ir.ui.view"]._get_branding_title()
        return info
