import base64
import io
import random
import requests
from datetime import datetime
from PIL import Image
import xlsxwriter

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError, UserError
from odoo.fields import Domain
from odoo.tools.sql import escape_psql

# Access level each position grants, on the scale of _access_level_for_user.
POSITION_LEVELS = {"pastor_gobierno": 3, "pastor": 2, "obrero": 2, "discipulador": 1}
# Positions a visitor may not choose on the public registration form.
PUBLIC_FORM_EXCLUDED_POSITIONS = {"pastor_gobierno"}
DNI_API_URL = "https://api.decolecta.com/v1/reniec/dni"


class ChurchMember(models.Model):
    _name = "church.member"
    _description = "Church Member"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _inherits = {"res.partner": "partner_id"}

    partner_id = fields.Many2one(
        "res.partner",
        required=True,
        ondelete="cascade",
        string="Contacto",
    )

    is_member = fields.Boolean(
        string="Es Miembro de la Iglesia",
        related="partner_id.is_member",
        store=True,
        readonly=False,
    )
    first_name = fields.Char(
        string="Nombre",
        compute="_compute_name_parts",
        inverse="_inverse_name_parts",
        store=True,
    )
    last_name = fields.Char(
        string="Apellido",
        compute="_compute_name_parts",
        inverse="_inverse_name_parts",
        store=True,
    )
    member_code = fields.Char(string="Codigo de miembro", readonly=True, copy=False)
    member_status = fields.Selection(
        [
            ("active", "Activo"),
            ("inactive", "Inactivo"),
            ("suspended", "Suspendido"),
        ],
        string="Estado del miembro",
        default="active",
    )
    membership_date = fields.Date(string="Fecha de ingreso")
    birth_date = fields.Date(string="Fecha de nacimiento")
    predio_id = fields.Many2one("iem.church.predio", string="Predio")
    red_id = fields.Many2one("iem.church.red", string="Red")
    discipulado_id = fields.Many2one("iem.church.discipulado", string="Discipulado")
    celula_id = fields.Many2one("iem.church.celula", string="Célula")
    current_position = fields.Selection(
        [
            ("pastor_gobierno", "Pastor(a) de Gobierno"),
            ("pastor", "Pastor(a)"),
            ("obrero", "Obrero(a)"),
            ("discipulador", "Discipulador(a)"),
            ("lider_celula", "Líder de Célula"),
            ("lider_entrenamiento", "Líder en Entrenamiento"),
            ("miembro", "Miembro"),
            ("visitante", "Visitante"),
        ],
        string="Cargo actual",
    )

    baptism_date = fields.Date(string="Fecha de bautismo")
    spiritual_encounter_date = fields.Date(string="Fecha encuentro con Dios")

    marital_status = fields.Selection(
        [
            ("single", "Soltero(a)"),
            ("married", "Casado(a)"),
            ("divorced", "Divorciado(a)"),
            ("widowed", "Viudo(a)"),
            ("separated", "Separado(a)"),
            ("union", "Conviviente"),
        ],
        string="Estado civil",
    )
    spouse_id = fields.Many2one("res.partner", string="Cónyuge")
    child_ids = fields.Many2many(
        "res.partner",
        "church_member_child_rel",
        "member_id",
        "partner_id",
        string="Hijos",
    )

    last_update_date = fields.Datetime(
        related="write_date",
        string="Fecha ultima actualizacion",
        readonly=True,
    )
    registered_by_id = fields.Many2one(
        "res.users",
        related="create_uid",
        string="Usuario que registro",
        readonly=True,
    )

    has_portal_user = fields.Boolean(
        string="Tiene usuario portal",
        compute="_compute_has_portal_user",
    )
    has_user = fields.Boolean(
        string="Tiene usuario",
        compute="_compute_has_portal_user",
    )

    def init(self):
        # Migration safeguard after removing `participante` from selection.
        self.env.cr.execute(
            """
            UPDATE church_member
               SET current_position = 'miembro'
             WHERE current_position = 'participante'
            """
        )

    @api.depends("partner_id.user_ids")
    def _compute_has_portal_user(self):
        for member in self:
            users = member.partner_id.user_ids
            member.has_portal_user = any(user.share for user in users)
            member.has_user = bool(users)

    def _get_access_group_ids(self):
        self.ensure_one()
        group_user = self.env.ref("base.group_user")
        position_group_map = {
            "pastor_gobierno": "iem_church_management.group_iem_pastor_gobierno",
            "pastor": "iem_church_management.group_iem_pastor",
            "obrero": "iem_church_management.group_iem_pastor",
            "discipulador": "iem_church_management.group_iem_discipulador",
        }
        group_ids = [group_user.id]
        group_xmlid = position_group_map.get(self.current_position)
        if group_xmlid:
            group_ids.append(self.env.ref(group_xmlid).id)
        return group_ids

    def _get_iem_security_group_ids(self):
        return [
            self.env.ref("iem_church_management.group_iem_admin").id,
            self.env.ref("iem_church_management.group_iem_pastor_gobierno").id,
            self.env.ref("iem_church_management.group_iem_pastor").id,
            self.env.ref("iem_church_management.group_iem_discipulador").id,
        ]

    def _apply_access_groups(self, users):
        """Give ``users`` the groups of this member's position, keeping their other groups."""
        self.ensure_one()
        dropped_group_ids = set(self._get_iem_security_group_ids()) | {
            self.env.ref("base.group_portal").id,
            self.env.ref("base.group_public").id,
        }
        target_group_ids = set(self._get_access_group_ids())
        for user in users:
            new_group_ids = (set(user.group_ids.ids) - dropped_group_ids) | target_group_ids
            user.write({"group_ids": [(6, 0, list(new_group_ids))]})

    def _sync_linked_user_groups_from_position(self):
        Users = self.env["res.users"].sudo().with_context(active_test=False)
        for member in self:
            # Portal users only become internal through "Otorgar acceso".
            users = Users.search([("partner_id", "=", member.partner_id.id), ("share", "=", False)])
            if users:
                member._apply_access_groups(users)

    @api.model
    def _user_access_level(self, user):
        return self.env["iem.church.member.list"]._access_level_for_user(user)

    def _check_position_change(self, position):
        """Nobody below admin may hand out a position above their own, or change their own."""
        if self.env.su:
            return
        level = self._user_access_level(self.env.user)
        if level >= 4:
            return
        if POSITION_LEVELS.get(position, 0) > level:
            raise AccessError(_("No puedes asignar un cargo superior al tuyo."))
        for member in self:
            if member.partner_id == self.env.user.partner_id:
                raise AccessError(_("No puedes cambiar tu propio cargo."))
            if POSITION_LEVELS.get(member.current_position, 0) > level:
                raise AccessError(_("No puedes cambiar el cargo de alguien con un cargo superior al tuyo."))

    def _check_can_manage_access(self, users=None):
        """Only pastors and above manage access, and never above their own level."""
        self.ensure_one()
        level = self._user_access_level(self.env.user)
        if level < 2:
            raise AccessError(_("No tienes permiso para gestionar accesos."))
        self.check_access("write")
        if level >= 4:
            return
        if self.partner_id == self.env.user.partner_id:
            raise AccessError(_("No puedes cambiar tu propio acceso."))
        if POSITION_LEVELS.get(self.current_position, 0) > level:
            raise AccessError(_("No puedes otorgar acceso a un cargo superior al tuyo."))
        if any(self._user_access_level(user) > level for user in users or []):
            raise AccessError(_("No puedes cambiar el acceso de un usuario con más permisos que tú."))

    @api.depends("name")
    def _compute_name_parts(self):
        for member in self:
            name = (member.name or "").strip()
            if name and "," in name:
                last, first = [part.strip() for part in name.split(",", 1)]
                member.first_name = first
                member.last_name = last
            else:
                member.first_name = name
                member.last_name = ""

    @api.constrains("first_name", "last_name")
    def _check_required_name_parts(self):
        for member in self:
            if not (member.first_name or "").strip() or not (member.last_name or "").strip():
                raise ValidationError(_("Nombre y Apellido son obligatorios."))

    def _scope_error_action(self, errors):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Proceso con observaciones",
                "message": "\n".join(["Errores:"] + errors),
                "type": "danger",
                "sticky": False,
            },
        }

    def _member_list_scope_domain(self):
        list_id = self.env.context.get("member_list_scope_id") or self.env.context.get("default_list_id")
        if not list_id:
            return []
        member_list = self.env["iem.church.member.list"].browse(int(list_id)).exists()
        if not member_list:
            return []
        return member_list._member_domain_by_scope()

    @api.model
    def _search(self, domain, offset=0, limit=None, order=None, *, active_test=True, bypass_access=False):
        scope_domain = self._member_list_scope_domain()
        if scope_domain:
            domain = Domain(domain) & Domain(scope_domain)
        return super()._search(
            domain,
            offset=offset,
            limit=limit,
            order=order,
            active_test=active_test,
            bypass_access=bypass_access,
        )

    def _check_scope_for_user(self, vals=None):
        if self.env.context.get("skip_scope_check"):
            return
        user = self.env.user
        if user.has_group("iem_church_management.group_iem_admin") or user.has_group("base.group_system"):
            return
        partner = user.partner_id
        target_predio = vals.get("predio_id") if vals else self.predio_id.id
        target_red = vals.get("red_id") if vals else self.red_id.id
        target_discipulado = vals.get("discipulado_id") if vals else self.discipulado_id.id
        message = _("No tienes permiso para agregar registros fuera de tu ámbito (Predio, Red, Discipulado).")

        if user.has_group("iem_church_management.group_iem_pastor_gobierno"):
            if not target_predio:
                raise UserError(message)
            if partner.predio_id and target_predio and partner.predio_id.id != target_predio:
                raise UserError(message)
        elif user.has_group("iem_church_management.group_iem_pastor"):
            if not target_predio or not target_red:
                raise UserError(message)
            if (
                (partner.predio_id and target_predio and partner.predio_id.id != target_predio)
                or (partner.red_id and target_red and partner.red_id.id != target_red)
            ):
                raise UserError(message)
        elif user.has_group("iem_church_management.group_iem_discipulador"):
            if not target_predio or not target_red or not target_discipulado:
                raise UserError(message)
            if (
                (partner.predio_id and target_predio and partner.predio_id.id != target_predio)
                or (partner.red_id and target_red and partner.red_id.id != target_red)
                or (partner.discipulado_id and target_discipulado and partner.discipulado_id.id != target_discipulado)
            ):
                raise UserError(message)

    @api.onchange("predio_id", "red_id", "discipulado_id")
    def _onchange_scope_notification(self):
        user = self.env.user
        if not user.has_group("iem_church_management.group_iem_discipulador"):
            return
        if not self.discipulado_id:
            return self._scope_error_action(
                [_("No tienes permiso para agregar registros fuera de tu ámbito (Predio, Red, Discipulado).")]
            )

    @api.onchange("predio_id")
    def _onchange_predio_id_reset_structure(self):
        for member in self:
            if member.red_id and member.red_id.predio_id != member.predio_id:
                member.red_id = False
            if member.red_id:
                continue
            member.discipulado_id = False
            member.celula_id = False

    @api.onchange("red_id")
    def _onchange_red_id_reset_structure(self):
        for member in self:
            if member.discipulado_id and member.discipulado_id.red_id != member.red_id:
                member.discipulado_id = False
            if member.celula_id and member.discipulado_id and member.celula_id.discipulado_id != member.discipulado_id:
                member.celula_id = False
            if not member.discipulado_id:
                member.celula_id = False

    @api.onchange("discipulado_id")
    def _onchange_discipulado_id_reset_structure(self):
        for member in self:
            if member.celula_id and member.celula_id.discipulado_id != member.discipulado_id:
                member.celula_id = False

    def _inverse_name_parts(self):
        for member in self:
            first = (member.first_name or "").strip()
            last = (member.last_name or "").strip()
            if first and last:
                member.name = f"{last}, {first}"
            elif first:
                member.name = first
            elif last:
                member.name = last
            else:
                member.name = ""

    @api.model_create_multi
    def create(self, vals_list):
        Partner = self.env["res.partner"]
        partner_fields = Partner._fields
        for vals in vals_list:
            self._check_scope_for_user(vals)
            self._check_position_change(vals.get("current_position"))
            identification_type_id = vals.get("iem_identification_type_id")
            identification_type = self.env["iem.identification.type"].browse(
                identification_type_id
            )
            vat = (vals.get("iem_document_number") or "").strip()
            if identification_type and vat:
                existing_partner = self.env["res.partner"].search(
                    [
                        ("iem_identification_type_id", "=", identification_type_id),
                        ("iem_document_number", "=", vat),
                    ],
                    limit=1,
                )
                if existing_partner:
                    raise ValidationError(
                        _("El documento ya está registrado en el contacto: %s.")
                        % existing_partner.display_name
                    )
            if not vals.get("partner_id"):
                partner_vals = {k: v for k, v in vals.items() if k in partner_fields}
                if not partner_vals.get("name"):
                    partner_vals["name"] = self._build_partner_name(
                        vals.get("first_name"),
                        vals.get("last_name"),
                    )
                partner = Partner.create(partner_vals)
                vals["partner_id"] = partner.id
            else:
                partner_vals = {k: v for k, v in vals.items() if k in partner_fields}
                if partner_vals:
                    Partner.browse(vals["partner_id"]).write(partner_vals)
            if not vals.get("member_code"):
                vals["member_code"] = self._generate_member_code(
                    vals.get("first_name") or partner_vals.get("name"),
                    vals.get("last_name"),
                )
        records = super().create(vals_list)
        records._sync_linked_user_groups_from_position()
        return records

    def write(self, vals):
        if "current_position" in vals:
            self._check_position_change(vals["current_position"])
        if {"predio_id", "red_id", "discipulado_id"} & set(vals.keys()):
            for member in self:
                merged = {
                    "predio_id": vals.get("predio_id", member.predio_id.id),
                    "red_id": vals.get("red_id", member.red_id.id),
                    "discipulado_id": vals.get("discipulado_id", member.discipulado_id.id),
                }
                member._check_scope_for_user(merged)
        if "iem_document_number" in vals or "iem_identification_type_id" in vals:
            for member in self:
                identification_type_id = vals.get(
                    "iem_identification_type_id",
                    member.iem_identification_type_id.id,
                )
                vat = (vals.get("iem_document_number") or member.iem_document_number or "").strip()
                if identification_type_id and vat:
                    existing_partner = self.env["res.partner"].search(
                        [
                            ("iem_identification_type_id", "=", identification_type_id),
                            ("iem_document_number", "=", vat),
                            ("id", "!=", member.partner_id.id),
                        ],
                        limit=1,
                    )
                    if existing_partner:
                        raise ValidationError(
                            _(
                                "El documento ya está registrado en el contacto: %s."
                            )
                            % existing_partner.display_name
                        )
        sync_groups = "current_position" in vals or "partner_id" in vals
        res = super().write(vals)
        partner_sync_fields = {"predio_id", "red_id", "discipulado_id", "celula_id", "membership_date"}
        if partner_sync_fields & set(vals.keys()):
            for member in self:
                partner_vals = {k: vals[k] for k in partner_sync_fields if k in vals}
                if partner_vals:
                    member.partner_id.write(partner_vals)
        if {"first_name", "last_name", "name"} & set(vals.keys()):
            for member in self:
                if member._needs_member_code_refresh():
                    member.member_code = member._generate_member_code(
                        member.first_name or member.name,
                        member.last_name,
                    )
        if sync_groups:
            self._sync_linked_user_groups_from_position()
        return res

    @api.constrains("predio_id", "red_id", "discipulado_id", "celula_id")
    def _check_membership_chain(self):
        for member in self:
            if member.red_id and member.predio_id and member.red_id.predio_id != member.predio_id:
                raise ValidationError(_("La Red no pertenece al Predio seleccionado."))
            if (
                member.discipulado_id
                and member.red_id
                and member.discipulado_id.red_id != member.red_id
            ):
                raise ValidationError(_("El Discipulado no pertenece a la Red seleccionada."))
            if (
                member.celula_id
                and member.discipulado_id
                and member.celula_id.discipulado_id != member.discipulado_id
            ):
                raise ValidationError(_("La Célula no pertenece al Discipulado seleccionado."))

    @api.model
    def _generate_member_code(self, first_name, last_name):
        def _letters(value, count):
            if not value:
                return "X" * count
            letters = "".join(ch for ch in value.upper() if ch.isalpha())
            letters = letters.ljust(count, "X")
            return letters[:count]

        prefix = f"{_letters(first_name, 2)}{_letters(last_name, 2)}"
        for _attempt in range(100):
            number = random.randint(1000, 9999)
            code = f"{prefix}{number}"
            if not self.search_count([("member_code", "=", code)]):
                return code
        return f"{prefix}{random.randint(100000, 999999)}"

    @api.model
    def _build_partner_name(self, first_name, last_name):
        first = (first_name or "").strip()
        last = (last_name or "").strip()
        if first and last:
            # Same order as _inverse_name_parts: "Apellidos, Nombres".
            return f"{last}, {first}"
        return first or last or ""

    def _needs_member_code_refresh(self):
        if not self.member_code:
            return True
        prefix = self.member_code[:4]
        return "X" in prefix

    @api.model
    def _is_dni_type(self, identification_type):
        if not identification_type:
            return False
        # Odoo 18 (l10n_latam_base) no tiene campo `code`
        code = (getattr(identification_type, "code", "") or "").strip().upper()
        l10n_pe_vat_code = (getattr(identification_type, "l10n_pe_vat_code", "") or "").strip().upper()
        name = (identification_type.name or "").strip().upper()
        return code == "DNI" or l10n_pe_vat_code == "1" or "DNI" in name

    @api.model
    def _fetch_dni_names(self, dni):
        """Look up a DNI in RENIEC and return ``(first_name, last_name)``.

        Raises UserError with a message for the user when the lookup cannot be done.
        """
        token = self.env["ir.config_parameter"].sudo().get_str("iem.dni_api_token")
        if not token:
            raise UserError(_("Falta configurar el token de la API de DNI."))
        try:
            response = requests.get(
                DNI_API_URL,
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                params={"numero": dni},
                timeout=10,
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise UserError(_("Error consultando la API de DNI: %s") % exc) from exc

        names = (payload.get("first_name") or "").strip()
        last_name = " ".join(
            part for part in [
                (payload.get("first_last_name") or "").strip(),
                (payload.get("second_last_name") or "").strip(),
            ] if part
        )
        if not (names or last_name):
            raise UserError(_("No se encontraron datos para el DNI ingresado."))
        return names.title(), last_name.title()

    def _find_duplicate_document_partner(self):
        self.ensure_one()
        return self.env["res.partner"].search(
            [
                ("iem_identification_type_id", "=", self.iem_identification_type_id.id),
                ("iem_document_number", "=", (self.iem_document_number or "").strip()),
                ("id", "!=", self.partner_id.id),
            ],
            limit=1,
        )

    @api.onchange("iem_document_number")
    def _onchange_vat_fetch_dni(self):
        for member in self:
            dni = (member.iem_document_number or "").strip()
            if not member.iem_identification_type_id or not dni:
                continue

            existing_partner = member._find_duplicate_document_partner()
            if existing_partner:
                message = _("El documento ya está registrado en el contacto: %s.") % existing_partner.display_name
                return {"warning": {"title": _("Documento"), "message": message}}
            if not self._is_dni_type(member.iem_identification_type_id):
                return {"warning": {"title": _("DNI"), "message": _("Seleccione tipo de documento DNI.")}}
            if not dni.isdigit() or len(dni) != 8:
                return {"warning": {"title": _("DNI"), "message": _("Ingrese un DNI valido de 8 digitos.")}}
            try:
                first_name, last_name = self._fetch_dni_names(dni)
            except UserError as exc:
                return {"warning": {"title": _("DNI"), "message": str(exc)}}
            if first_name:
                member.first_name = first_name
            if last_name:
                member.last_name = last_name

    def action_fetch_dni(self):
        self.ensure_one()
        dni = (self.iem_document_number or "").strip()
        if not self._is_dni_type(self.iem_identification_type_id):
            return self._notify(_("DNI"), _("Seleccione tipo de documento DNI."), "warning")
        if not dni.isdigit() or len(dni) != 8:
            return self._notify(_("DNI"), _("Ingrese un DNI valido de 8 digitos."), "warning")

        existing_partner = self._find_duplicate_document_partner()
        if existing_partner:
            return self._notify(
                _("DNI"),
                _("El DNI ya está registrado en el contacto: %s.") % existing_partner.display_name,
                "warning",
            )
        try:
            first_name, last_name = self._fetch_dni_names(dni)
        except UserError as exc:
            return self._notify(_("DNI"), str(exc), "danger")

        vals = {}
        if first_name:
            vals["first_name"] = first_name
        if last_name:
            vals["last_name"] = last_name
        self.write(vals)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("DNI"),
                "message": _("Datos actualizados correctamente."),
                "sticky": False,
                "type": "success",
                "next": {"type": "ir.actions.client", "tag": "reload"},
            },
        }

    def _linked_users(self):
        self.ensure_one()
        return self.env["res.users"].sudo().with_context(active_test=False).search(
            [("partner_id", "=", self.partner_id.id)]
        )

    def action_grant_access(self):
        self.ensure_one()
        users = self._linked_users()
        self._check_can_manage_access(users)
        self._check_position_gives_access()
        if users:
            self._apply_access_groups(users[:1])
            users[:1].write({"active": True, **self._access_user_locale_vals(users[:1])})
            users[:1].with_context(create_user=True).action_reset_password()
            return self._show_user(users[:1])

        email = (self.email or "").strip().lower()
        if not email:
            raise UserError(_("El contacto debe tener un correo para crear el usuario."))
        Users = self.env["res.users"].sudo().with_context(active_test=False)
        existing = self._find_user_by_email(email)
        if existing:
            return self._link_existing_user(existing)
        user = Users.create(
            {
                "name": self.name,
                "login": email,
                "partner_id": self.partner_id.id,
                "group_ids": [(6, 0, self._get_access_group_ids())],
                "company_id": self.env.company.id,
                "company_ids": [(6, 0, [self.env.company.id])],
                **self._access_user_locale_vals(self.partner_id),
            }
        )
        return self._show_user(user)

    def _access_user_locale_vals(self, record):
        """Language and time zone for the new account, so its emails are in Spanish.

        A partner created without a language gets English. Members never pick one,
        so fall back to the language of whoever grants the access.
        """
        vals = {}
        installed = {code for code, _name in self.env["res.lang"].get_installed()}
        if (not record.lang or record.lang == "en_US") and self.env.user.lang in installed:
            vals["lang"] = self.env.user.lang
        if not record.tz:
            vals["tz"] = self.env.user.tz or self.env.company.partner_id.tz or "America/Lima"
        # The user form shows "phone"; members fill in "Celular".
        if not record.phone and self.iem_mobile:
            vals["phone"] = self.iem_mobile
        return vals

    def _show_user(self, user):
        """Open the saved user. Odoo's _action_show has no res_id, so the form opened empty."""
        return {
            "type": "ir.actions.act_window",
            "res_model": "res.users",
            "res_id": user.id,
            "name": user.name,
            "view_mode": "form",
            "views": [[self.env.ref("base.view_users_form").id, "form"]],
            "context": {"create": False},
            "target": "current",
        }

    def _check_position_gives_access(self):
        if len(self._get_access_group_ids()) < 2:
            raise UserError(
                _("Elige primero el cargo del miembro (discipulador, obrero, pastor o pastor de gobierno). Ese cargo da el acceso.")
            )

    def _find_user_by_email(self, email):
        """User whose login or email is this email, without caring about upper case."""
        pattern = escape_psql(email)
        users = self.env["res.users"].sudo().with_context(active_test=False).search(
            ["|", ("login", "=ilike", pattern), ("email", "=ilike", pattern)]
        )
        if len(users) > 1:
            raise UserError(
                _("Hay varios usuarios con el correo %(email)s: %(logins)s. Deja uno solo desde Ajustes > Usuarios.")
                % {"email": email, "logins": ", ".join(users.mapped("login"))}
            )
        return users

    def _link_existing_user(self, user):
        """Move an existing account onto this member's contact instead of creating another one."""
        other_member = self.sudo().search([("partner_id", "=", user.partner_id.id), ("id", "!=", self.id)], limit=1)
        if user.has_group("base.group_system") or user == self.env.user or other_member:
            # Never take over an account that belongs to an admin, to you or to another member.
            raise UserError(
                _("El usuario %(login)s ya pertenece a otra persona. Usa otro correo para este miembro.")
                % {"login": user.login}
            )
        self._check_can_manage_access(user)
        old_partner = user.partner_id
        user.write({"partner_id": self.partner_id.id, "active": True, **self._access_user_locale_vals(self.partner_id)})
        self._apply_access_groups(user)
        # The account's old contact is now an empty copy of this member.
        if old_partner and not old_partner.with_context(active_test=False).user_ids and old_partner != self.env.company.partner_id:
            old_partner.active = False
        return self._show_user(user)

    def action_sync_access(self):
        self.ensure_one()
        users = self._linked_users()
        if not users:
            return self.action_grant_access()
        self._check_can_manage_access(users)
        self._apply_access_groups(users)
        users.write({"active": True})
        return self._show_user(users[:1])

    def action_revoke_access(self):
        self.ensure_one()
        users = self._linked_users()
        self._check_can_manage_access(users)
        if users:
            users.write({"active": False})
        return True

    @api.ondelete(at_uninstall=False)
    def _unlink_except_with_contributions(self):
        # sudo: contributions outside the user's scope must block the deletion too.
        contributions = self.env["iem.financial.contribution"].sudo().search([("member_id", "in", self.ids)])
        if contributions:
            raise UserError(_(
                "No se puede eliminar a %s porque tiene contribuciones registradas. "
                "Cambia su estado a Inactivo.", ", ".join(contributions.member_id.mapped("name")),
            ))

    def unlink(self):
        partners = self.mapped("partner_id")
        res = super(ChurchMember, self.with_context(skip_church_member_partner_cleanup=True)).unlink()
        if not self.env.context.get("skip_church_member_partner_cleanup") and partners:
            partners.with_context(skip_church_member_partner_cleanup=True).unlink()
        return res

    def _notify(self, title, message, notif_type, sticky=False):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": title,
                "message": message,
                "sticky": sticky,
                "type": notif_type,
            },
        }

    def _get_related_member_for_partner(self, partner):
        self.ensure_one()
        if not partner:
            return self.env["church.member"]
        return self.env["church.member"].search([("partner_id", "=", partner.id)], limit=1)

    def _format_report_date(self, value):
        return value.strftime("%d/%m/%Y") if value else ""

    def _get_family_report_rows(self):
        self.ensure_one()
        child_list = self.child_ids[:4]
        spouse_member = self._get_related_member_for_partner(self.spouse_id)
        child_members = {
            partner.id: self._get_related_member_for_partner(partner)
            for partner in child_list
        }
        return [
            {
                "label": "Padre",
                "name": "",
                "birth_date": "",
                "baptism_date": "",
                "alive": "",
            },
            {
                "label": "Madre",
                "name": "",
                "birth_date": "",
                "baptism_date": "",
                "alive": "",
            },
            {
                "label": "Conyugue",
                "name": self.spouse_id.name or "",
                "birth_date": self._format_report_date(spouse_member.birth_date if spouse_member else False),
                "baptism_date": self._format_report_date(spouse_member.baptism_date if spouse_member else False),
                "alive": "",
            },
        ] + [
            {
                "label": f"Hijo{index}",
                "name": partner.name or "",
                "birth_date": self._format_report_date(child_members.get(partner.id).birth_date if child_members.get(partner.id) else False),
                "baptism_date": self._format_report_date(child_members.get(partner.id).baptism_date if child_members.get(partner.id) else False),
                "alive": "",
            }
            for index, partner in enumerate(child_list, start=1)
        ] + [
            {
                "label": f"Hijo{index}",
                "name": "",
                "birth_date": "",
                "baptism_date": "",
                "alive": "",
            }
            for index in range(len(child_list) + 1, 5)
        ]

    @api.model
    def _export_basic_list_xlsx(self, members, filename=None, extra_headers=None, extra_values_by_member=None):
        members = members.sorted(
            key=lambda m: (
                (m.last_name or "").lower(),
                (m.first_name or "").lower(),
                m.id,
            )
        )

        today = fields.Date.context_today(self)
        field_meta = self.fields_get(["gender", "current_position"])
        gender_labels = dict(field_meta["gender"]["selection"])
        current_position_labels = dict(field_meta["current_position"]["selection"])
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {"in_memory": True})
        worksheet = workbook.add_worksheet("Membresia")
        header_fmt = workbook.add_format({"bold": True})
        date_fmt = workbook.add_format({"num_format": "dd/mm/yyyy"})
        headers = [
            "Nombres",
            "Apellidos",
            "Tipo de documento",
            "Numero de documento",
            "Fecha de nacimiento",
            "Edad",
            "Telefono",
            "Cargo actual",
            "Sexo",
            "Predio",
            "Red",
            "Discipulado",
            "Celula",
        ]
        extra_headers = extra_headers or []
        headers.extend(extra_headers)
        for col, title in enumerate(headers):
            worksheet.write_string(0, col, title, header_fmt)

        row_idx = 1
        for member in members:
            age = ""
            if member.birth_date:
                age = today.year - member.birth_date.year
                if (today.month, today.day) < (member.birth_date.month, member.birth_date.day):
                    age -= 1
            row_vals = [
                member.first_name or "",
                member.last_name or "",
                member.iem_identification_type_id.display_name or "",
                member.iem_document_number or "",
                member.birth_date or "",
                age,
                member.iem_mobile or member.phone or "",
                current_position_labels.get(member.current_position, ""),
                gender_labels.get(member.gender, ""),
                member.predio_id.display_name or "",
                member.red_id.display_name or "",
                member.discipulado_id.display_name or "",
                member.celula_id.display_name or "",
            ]
            if extra_headers:
                extra_vals = (extra_values_by_member or {}).get(member.id, [])
                normalized_extra_vals = list(extra_vals[: len(extra_headers)])
                if len(normalized_extra_vals) < len(extra_headers):
                    normalized_extra_vals.extend([""] * (len(extra_headers) - len(normalized_extra_vals)))
                row_vals.extend(normalized_extra_vals)

            row_height = None
            for col, val in enumerate(row_vals):
                if col == 4 and member.birth_date:
                    worksheet.write_datetime(
                        row_idx,
                        col,
                        datetime.combine(member.birth_date, datetime.min.time()),
                        date_fmt,
                    )
                elif (
                    col >= 13
                    and isinstance(val, dict)
                    and val.get("type") == "image"
                    and val.get("value")
                ):
                    image_bytes = base64.b64decode(val["value"])
                    image_stream = io.BytesIO(image_bytes)
                    with Image.open(io.BytesIO(image_bytes)) as img:
                        width_px, height_px = img.size
                    max_width_px = 120
                    max_height_px = 133
                    scale = min(
                        max_width_px / width_px if width_px else 1,
                        max_height_px / height_px if height_px else 1,
                        1,
                    )
                    worksheet.write(row_idx, col, "")
                    worksheet.insert_image(
                        row_idx,
                        col,
                        "imagen.png",
                        {
                            "image_data": image_stream,
                            "x_scale": scale,
                            "y_scale": scale,
                            "x_offset": 2,
                            "y_offset": 2,
                            "object_position": 1,
                        },
                    )
                    row_height = max(row_height or 0, 100)
                elif isinstance(val, str):
                    # write_string keeps text that starts with "=" from becoming a formula.
                    worksheet.write_string(row_idx, col, val)
                else:
                    worksheet.write(row_idx, col, val)
            if row_height:
                worksheet.set_row(row_idx, row_height)
            row_idx += 1

        worksheet.set_column(0, 12, 20)
        for col, title in enumerate(headers[13:], start=13):
            extra_index = col - 13
            column_has_images = any(
                isinstance((extra_values_by_member or {}).get(member.id, [])[extra_index], dict)
                and (extra_values_by_member or {}).get(member.id, [])[extra_index].get("type") == "image"
                for member in members
                if len((extra_values_by_member or {}).get(member.id, [])) > extra_index
            )
            if column_has_images:
                worksheet.set_column(col, col, 18)
        workbook.close()
        xlsx_data = output.getvalue()
        filename = filename or f"lista_membresia_{fields.Date.to_string(today)}.xlsx"
        attachment = self.env["ir.attachment"].create(
            {
                "name": filename,
                "type": "binary",
                "raw": xlsx_data,
                "mimetype": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "res_model": "church.member",
                "public": False,
            }
        )
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{attachment.id}?download=true",
            "target": "self",
        }

    @api.model
    def action_export_basic_list_xlsx(self):
        members = self
        active_domain = self.env.context.get("active_domain")
        if self.env.context.get("export_all_members"):
            members = self.search(active_domain or [])
        elif not members and active_domain:
            members = self.search(active_domain)
        elif not members:
            members = self.search([])
        return self._export_basic_list_xlsx(members)

    @api.model
    def action_export_basic_list_csv(self):
        # Backward compatibility for existing action bindings.
        return self.action_export_basic_list_xlsx()
