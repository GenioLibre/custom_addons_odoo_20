from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError

# Fields the access rules read from the user's own contact.
SCOPE_FIELDS = {"predio_id", "red_id", "discipulado_id", "celula_id"}


class IemIdentificationType(models.Model):
    _name = "iem.identification.type"
    _description = "Tipo de documento de identidad"
    _order = "name"

    name = fields.Char(required=True)
    l10n_pe_vat_code = fields.Char(string="Código SUNAT")
    active = fields.Boolean(default=True)


class ResPartner(models.Model):
    _inherit = "res.partner"

    iem_document_number = fields.Char(string="Número de documento", index=True, copy=False)
    iem_mobile = fields.Char(string="Celular")

    iem_identification_type_id = fields.Many2one(
        "iem.identification.type", string="Tipo de documento", ondelete="restrict",
    )
    _unique_document_type_vat = models.Constraint(
        "UNIQUE(iem_identification_type_id, iem_document_number)",
        "El documento ya está registrado en otro contacto.",
    )

    country_id = fields.Many2one(
        "res.country",
        default=lambda self: self.env["res.country"].search([("code", "=", "PE")], limit=1)
        or self.env.company.country_id,
    )
    # Only the public registration form marks new contacts as members; in the backend it is set by hand.
    is_member = fields.Boolean(string="Es Miembro de la Iglesia", default=False)
    gender = fields.Selection(
        [
            ("male", "Masculino"),
            ("female", "Femenino"),
        ],
        string="Sexo",
    )

    # No column: the access rules use it to tell members' contacts from the rest.
    iem_church_member_ids = fields.One2many("church.member", "partner_id", string="Fichas de miembro")

    def write(self, vals):
        if not self.env.su:
            if SCOPE_FIELDS & vals.keys():
                self._check_scope_change_allowed()
            if "email" in vals:
                self._check_email_change_allowed()
        res = super().write(vals)
        if SCOPE_FIELDS & vals.keys() and self.sudo().with_context(active_test=False).user_ids:
            # Odoo caches each user's access rules with the predio, red and discipulado in them.
            self.env.transaction.invalidate_ormcache()
        return res

    def _check_email_change_allowed(self):
        """Password resets go to this address: it must not be changed from a lower level."""
        level_of = self.env["iem.church.member.list"]._access_level_for_user
        level = level_of(self.env.user)
        users = self.sudo().with_context(active_test=False).user_ids - self.env.user
        if level < 4 and any(level_of(user) > level for user in users):
            raise AccessError(_("No puedes cambiar el correo de un usuario con un nivel superior al tuyo."))

    def _check_scope_change_allowed(self):
        """The record rules read the scope from the user's contact: keep users from widening their own."""
        level_of = self.env["iem.church.member.list"]._access_level_for_user
        level = level_of(self.env.user)
        if level >= 4:
            return
        for partner in self:
            if partner == self.env.user.partner_id:
                raise AccessError(_("No puedes cambiar tu propio Predio, Red, Discipulado o Célula."))
            users = partner.sudo().with_context(active_test=False).user_ids.filtered(lambda user: not user.share)
            if any(level_of(user) >= level for user in users):
                raise AccessError(
                    _("No puedes cambiar el Predio, Red, Discipulado o Célula de un usuario con tu mismo nivel o superior.")
                )

    def unlink(self):
        if not self.env.context.get("skip_church_member_partner_cleanup"):
            members = self.env["church.member"].search([("partner_id", "in", self.ids)])
            if members:
                members.with_context(skip_church_member_partner_cleanup=True).unlink()
        return super().unlink()
    role_id = fields.Many2one("iem.church.role", string="Rol/Cargo")
    predio_id = fields.Many2one("iem.church.predio", string="Predio")
    red_id = fields.Many2one("iem.church.red", string="Red")
    discipulado_id = fields.Many2one("iem.church.discipulado", string="Discipulado")
    celula_id = fields.Many2one("iem.church.celula", string="Celula")
    membership_date = fields.Date(string="Fecha ingreso")
    district = fields.Char(string="Distrito")
    @api.constrains("predio_id", "red_id", "discipulado_id", "celula_id")
    def _check_membership_chain(self):
        for partner in self:
            if partner.red_id and partner.predio_id and partner.red_id.predio_id != partner.predio_id:
                raise ValidationError(_("La Red no pertenece al Predio seleccionado."))
            if (
                partner.discipulado_id
                and partner.red_id
                and partner.discipulado_id.red_id != partner.red_id
            ):
                raise ValidationError(_("El Discipulado no pertenece a la Red seleccionada."))
            if (
                partner.celula_id
                and partner.discipulado_id
                and partner.celula_id.discipulado_id != partner.discipulado_id
            ):
                raise ValidationError(_("La Celula no pertenece al Discipulado seleccionado."))
