# -*- coding: utf-8 -*-

import re

from odoo import api, models


CONFIG_PARAM_WEB_WINDOW_TITLE = "web.base.title"
CONFIG_PARAM_WEB_FAVICON = "gl_branding_lite.web_favicon"

ODOO_LINK_RE = re.compile(r'<a[^>]*href="https?://(?:www\.)?odoo\.com[^"]*"[^>]*>\s*Odoo\s*</a>')
ODOO_WORD_RE = re.compile(r"\bOdoo(?: S\.A\.|(?!\w))")


def _debrand(text, brand):
    if not text or "Odoo" not in text:
        return text
    return ODOO_WORD_RE.sub(brand, ODOO_LINK_RE.sub(brand, str(text)))


class IrUiView(models.Model):
    _inherit = "ir.ui.view"

    @api.model
    def _get_branding_favicon_url(self):
        favicon = self.env["ir.config_parameter"].sudo().get_str(CONFIG_PARAM_WEB_FAVICON)
        return f"data:image/png;base64,{favicon}" if favicon else False

    @api.model
    def _get_branding_title(self):
        """Nombre de marca: título configurado o, en su defecto, el nombre de la compañía."""
        title = self.env["ir.config_parameter"].sudo().get_str(CONFIG_PARAM_WEB_WINDOW_TITLE, "")
        return (title or "").strip() or self.env.company.sudo().name or ""

    @api.model
    def _render_template(self, template, values=None):
        if template in ("web.login", "web.webclient_bootstrap"):
            values = dict(values or {})
            values["title"] = self._get_branding_title()
        return super()._render_template(template, values)

    @api.model
    def _gl_debrand_data(self):
        """Quita la marca Odoo de datos visibles (nombre de la PWA, OdooBot,
        correo de invitación de usuarios)."""
        brand = self._get_branding_title()
        if not brand:
            return

        icp = self.env["ir.config_parameter"].sudo()
        if not icp.get_str("web.web_app_name"):
            icp.set_str("web.web_app_name", brand)

        for xmlid in ("base.partner_root", "base.user_root"):
            record = self.env.ref(xmlid, raise_if_not_found=False)
            if record and record.sudo().name == "OdooBot":
                record.sudo().name = "Bot"

        template = self.env.ref("auth_signup.set_password_email", raise_if_not_found=False)
        if template:
            for lang, _name in self.env["res.lang"].get_installed():
                tmpl = template.sudo().with_context(lang=lang)
                vals = {}
                for field in ("subject", "body_html"):
                    value = tmpl[field]
                    new_value = _debrand(value, brand)
                    if new_value != value:
                        vals[field] = new_value
                if vals:
                    tmpl.write(vals)
