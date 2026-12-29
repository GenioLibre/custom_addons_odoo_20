from odoo import _, api, fields, models


class ResUsers(models.Model):
    _inherit = "res.users"

    # Not stored: res.users must not get new columns (see CLAUDE.md).
    iem_greeting_name = fields.Char(compute="_compute_iem_greeting_name")

    @api.depends("name")
    def _compute_iem_greeting_name(self):
        """First name for "Estimado(a) ...": member names are saved as "Apellidos, Nombres"."""
        for user in self:
            name = (user.name or "").strip()
            user.iem_greeting_name = name.split(",", 1)[1].strip() if "," in name else name

    def _iem_in_scope(self, vals):
        """Whether these predio_id, red_id and discipulado_id fall inside what the user is in charge of.

        Keep in step with the ir.access records of church.member.
        """
        self.ensure_one()
        partner = self.sudo().partner_id
        level = self.env["iem.church.member.list"]._access_level_for_user(self)
        if level >= 4:
            return True
        if level >= 2 and vals.get("red_id"):
            if self.env["iem.church.red"].sudo().browse(vals["red_id"]).pastor_id == partner:
                return True
        field = {3: "predio_id", 2: "red_id", 1: "discipulado_id"}.get(level)
        return bool(field and vals.get(field) and vals[field] == partner[field].id)

    def _notify_security_setting_update(self, subject, content, mail_values=None, **kwargs):
        """Send security update emails in Spanish, without Odoo branding."""
        # Before the module update the new template is not there yet, and this runs at login.
        template = (
            "iem_church_management.account_security_alert"
            if self.env.ref("iem_church_management.account_security_alert", raise_if_not_found=False)
            else "mail.account_security_alert"
        )
        mail_create_values = []
        for user in self:
            renderer = self.env["mail.render.mixin"].with_context(lang=user.lang or self.env.lang or "en_US")
            values = user._notify_security_setting_update_prepare_values(content, **kwargs)
            values["suggest_2fa"] = False
            body_html = renderer._render_template(
                template,
                model="res.users",
                res_ids=user.ids,
                engine="qweb_view",
                options={"post_process": True},
                add_context=values,
            )[user.id]
            body_html = renderer._render_encapsulate(
                "mail.mail_notification_light",
                body_html,
                add_context={"model_description": _("Cuenta")},
                context_record=user,
            )

            vals = {
                "auto_delete": True,
                "body_html": body_html,
                "author_id": self.env.user.partner_id.id,
                "email_from": (
                    user.company_id.partner_id.email_formatted
                    or self.env.user.email_formatted
                    or self.env.ref("base.user_root").email_formatted
                ),
                "email_to": kwargs.get("force_email") or user.email_formatted,
                "subject": subject,
            }

            if mail_values:
                vals.update(mail_values)

            mail_create_values.append(vals)

        return self.env["mail.mail"].sudo().create(mail_create_values)
