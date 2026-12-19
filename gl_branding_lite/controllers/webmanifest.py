# -*- coding: utf-8 -*-

from odoo.http import request

from odoo.addons.web.controllers.webmanifest import WebManifest


class GlWebManifest(WebManifest):

    def _get_webmanifest(self):
        manifest = super()._get_webmanifest()
        if manifest.get("name") == "Odoo":
            manifest["name"] = request.env["ir.ui.view"].sudo()._get_branding_title()
        return manifest
