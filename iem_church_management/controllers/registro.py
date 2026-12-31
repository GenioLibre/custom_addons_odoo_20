import hmac
import ipaddress
import threading
import time
from collections import defaultdict, deque
from datetime import datetime
from urllib.parse import quote

from odoo import http, fields, _
from odoo.exceptions import ValidationError, UserError
from odoo.http import request
from odoo.tools.binary import BinaryBytes
from odoo.tools.image import image_process

from ..models.church_member import PUBLIC_FORM_EXCLUDED_POSITIONS

# Wrong access passwords allowed per IP address before it has to wait. Generous: a whole
# church shares one address, and the right password is refused too while it waits.
# Kept in memory, so each worker process counts on its own.
_MAX_FAILED_ATTEMPTS = 100
_FAILED_ATTEMPTS_WINDOW = 600
_failed_attempts = defaultdict(deque)
_failed_attempts_lock = threading.Lock()
# Submissions allowed per IP address and form. Generous, because several leaders
# may report from the same church network at the same time.
_MAX_SUBMISSIONS_PER_IP = 300
_SUBMISSIONS_WINDOW = 600
_submissions = defaultdict(deque)

# The lowest level each position chooses on the public form; every other position goes down to a cell.
_POSITION_SCOPE_FIELDS = {"pastor": "red_id", "obrero": "red_id", "discipulador": "discipulado_id"}


class IemChurchWebsite(http.Controller):
    def _access_verified_key(self):
        return "iem_public_member_form_access_verified"

    def _access_verified_at_key(self):
        return "iem_public_member_form_access_verified_at"

    def _access_verify_ttl_seconds(self):
        # Keep this short to reduce risk on shared/public devices.
        return 600

    def _get_partner_location_suggestions(self, country_id):
        partner_model = request.env["res.partner"].sudo()
        domain = [("country_id", "=", country_id)] if country_id else []

        def suggestions(field):
            rows = partner_model._read_group(domain + [(field, "!=", False)], groupby=[field])
            return sorted({value.strip() for (value,) in rows if value and value.strip()})

        return suggestions("city"), suggestions("district")

    def _get_public_form_settings(self):
        params = request.env["ir.config_parameter"].sudo()
        return {
            "access_password": (params.get_str("iem.public_member_form_password") or "").strip(),
            "rate_limit_seconds": (params.get_int("iem.public_member_form_rate_limit", 60) or 60),
        }

    def _client_address(self):
        """The visitor's address, also when the site is published through Cloudflare.

        Its tunnel connects from the local network, so every visitor would look like the same one.
        The header is not trusted from a public address: anybody could write it.
        """
        address = request.httprequest.remote_addr or ""
        try:
            if ipaddress.ip_address(address).is_private:
                return str(ipaddress.ip_address(request.httprequest.headers.get("CF-Connecting-IP", "")))
        except ValueError:
            pass
        return address

    def _recent_failed_attempts(self, address, now):
        attempts = _failed_attempts[address]
        while attempts and now - attempts[0] > _FAILED_ATTEMPTS_WINDOW:
            attempts.popleft()
        return attempts

    def _submit_too_soon(self, session_key, rate_limit_seconds):
        """True when this session, or this IP address, has been submitting too often."""
        now = time.time()
        last_submit = request.session.get(session_key)
        if last_submit and now - last_submit < rate_limit_seconds:
            return True
        with _failed_attempts_lock:
            submissions = _submissions[session_key, self._client_address()]
            while submissions and now - submissions[0] > _SUBMISSIONS_WINDOW:
                submissions.popleft()
            return len(submissions) >= _MAX_SUBMISSIONS_PER_IP

    def _remember_submit(self, session_key):
        now = time.time()
        request.session[session_key] = int(now)
        with _failed_attempts_lock:
            _submissions[session_key, self._client_address()].append(now)

    def _check_access_password(self, password):
        """Return an error message, or False when ``password`` opens the public forms."""
        expected = self._get_public_form_settings()["access_password"]
        if not expected:
            return _("El formulario no está disponible: falta configurar la clave de acceso.")
        address = self._client_address()
        now = time.time()
        with _failed_attempts_lock:
            if len(self._recent_failed_attempts(address, now)) >= _MAX_FAILED_ATTEMPTS:
                return _("Demasiados intentos fallidos. Espera unos minutos e inténtalo de nuevo.")
        if hmac.compare_digest((password or "").strip().encode(), expected.encode()):
            return False
        with _failed_attempts_lock:
            self._recent_failed_attempts(address, now).append(now)
        return _("La clave no es correcta. El formulario no sera guardado.")

    def _validate_access(self, password, verified_key, verified_at_key):
        error = self._check_access_password(password)
        request.session[verified_key] = not error
        request.session[verified_at_key] = 0 if error else int(time.time())
        if error:
            return request.make_json_response({"ok": False, "message": error})
        return request.make_json_response({"ok": True})

    def _session_access_is_valid(self, verified_key, verified_at_key):
        verified_at = int(request.session.get(verified_at_key) or 0)
        return bool(
            request.session.get(verified_key)
            and verified_at
            and int(time.time()) - verified_at <= self._access_verify_ttl_seconds()
        )

    def _member_form_access_is_valid(self):
        return self._session_access_is_valid(self._access_verified_key(), self._access_verified_at_key())

    def _public_position_options(self):
        selection = request.env["church.member"]._fields["current_position"]._description_selection(request.env)
        return [option for option in selection if option[0] not in PUBLIC_FORM_EXCLUDED_POSITIONS]

    def _get_position_scope_values(self, scope_field, record_id):
        """Everything above the chosen red, discipulado or cell comes from it, not from the visitor."""
        model = {
            "red_id": "iem.church.red", "discipulado_id": "iem.church.discipulado", "celula_id": "iem.church.celula",
        }[scope_field]
        record = request.env[model].sudo().browse(record_id).exists()
        if not record.active:
            return {}
        celula = record if scope_field == "celula_id" else request.env["iem.church.celula"]
        discipulado = record if scope_field == "discipulado_id" else celula.discipulado_id
        red = record if scope_field == "red_id" else discipulado.red_id
        return {
            "predio_id": red.predio_id.id, "red_id": red.id, "discipulado_id": discipulado.id, "celula_id": celula.id,
        }

    def _get_public_form_reference_data(self):
        env = request.env
        member_model = env["church.member"].sudo()
        current_position_options = self._public_position_options()
        marital_status_options = member_model._fields["marital_status"].selection
        peru = env["res.country"].sudo().search([("code", "=", "PE")], limit=1)
        province_suggestions, district_suggestions = self._get_partner_location_suggestions(peru.id)
        return {
            "identification_types": env["iem.identification.type"].sudo().search([], order="name asc"),
            "states": env["res.country.state"].sudo().search([("country_id.code", "=", "PE")], order="name asc"),
            "countries": env["res.country"].sudo().search([], order="name asc"),
            "peru_country_id": peru.id or False,
            "province_suggestions": province_suggestions,
            "district_suggestions": district_suggestions,
            "predios": env["iem.church.predio"].sudo().search([], order="name asc"),
            "redes": env["iem.church.red"].sudo().search([], order="name asc"),
            "discipulados": env["iem.church.discipulado"].sudo().search([], order="name asc"),
            "celulas": env["iem.church.celula"].sudo().search([], order="name asc"),
            "current_position_options": current_position_options,
            "position_scope_fields": _POSITION_SCOPE_FIELDS,
            "marital_status_options": marital_status_options,
        }

    def _render_public_form(self, form=None, error=False, success=False):
        values = {
            "error": error,
            "success": success,
            "success_name": (form or {}).get("member_name") or "",
            "form": form or {},
        }
        values.update(self._get_public_form_reference_data())
        return request.render("iem_church_management.church_member_public_form", values)

    def _to_int_or_false(self, value):
        try:
            return int(value) if value else False
        except (TypeError, ValueError):
            return False

    def _rate_limit_key(self):
        return "iem_public_member_form_last_submit"

    def _list_access_verified_key(self):
        return "iem_public_member_list_form_access_verified"

    def _list_access_verified_at_key(self):
        return "iem_public_member_list_form_access_verified_at"

    def _list_rate_limit_key(self):
        return "iem_public_member_list_form_last_submit"

    def _weekly_attendance_access_verified_key(self):
        return "iem_public_weekly_attendance_access_verified"

    def _weekly_attendance_access_verified_at_key(self):
        return "iem_public_weekly_attendance_access_verified_at"

    def _weekly_attendance_rate_limit_key(self):
        return "iem_public_weekly_attendance_last_submit"

    def _is_dni_type(self, identification_type):
        if not identification_type:
            return False
        code = (getattr(identification_type, "code", "") or "").strip().upper()
        l10n_pe_vat_code = (getattr(identification_type, "l10n_pe_vat_code", "") or "").strip().upper()
        name = (identification_type.name or "").strip().upper()
        return code == "DNI" or l10n_pe_vat_code == "1" or "DNI" in name

    def _find_existing_document(self, identification_type_id, vat):
        return request.env["res.partner"].sudo().search(
            [
                ("iem_identification_type_id", "=", identification_type_id),
                ("iem_document_number", "=", vat),
            ],
            limit=1,
        )

    def _get_online_member_lists(self):
        return request.env["iem.church.member.list"].sudo().search(
            [("active", "=", True), ("website_registration_enabled", "=", True)],
            order="name asc",
        )

    def _selection_label(self, record, field_name, value):
        selection = dict(record._fields[field_name].selection)
        return selection.get(value, value or "")

    def _serialize_online_list(self, member_list):
        info_items = []
        if member_list.predio_id:
            info_items.append({"label": "Predio", "value": member_list.predio_id.display_name})
        if member_list.red_id:
            info_items.append({"label": "Red", "value": member_list.red_id.display_name})
        if member_list.discipulado_id:
            info_items.append({"label": "Discipulado", "value": member_list.discipulado_id.display_name})
        if member_list.celula_id:
            info_items.append({"label": "Célula", "value": member_list.celula_id.display_name})
        return {
            "id": member_list.id,
            "name": member_list.name,
            "vacancies": member_list.vacancies,
            "predefined_list": member_list.predefined_list,
            "vacancies_exhausted": (
                not member_list.predefined_list
                and member_list.vacancies > 0
                and member_list.member_count >= member_list.vacancies
            ),
            "vacancies_remaining": (
                max(member_list.vacancies - member_list.member_count, 0)
                if member_list.vacancies > 0
                else 0
            ),
            "details": member_list.details or "",
            "has_details": bool(member_list.details),
            "info_items": info_items,
            "has_extra_step": member_list._website_has_extra_step(),
            "show_boolean_extra": member_list.show_boolean_extra,
            "show_amount_extra": member_list.show_amount_extra,
            "show_text_extra": member_list.show_text_extra,
            "show_image_extra": member_list.show_image_extra,
            "boolean_extra_label": member_list.boolean_extra_label or "Si/No",
            "amount_extra_label": member_list.amount_extra_label or "Monto",
            "text_extra_label": member_list.text_extra_label or "Notas",
            "image_extra_label": member_list.image_extra_label or "Imagen",
            "currency_symbol": member_list.currency_id.symbol or "",
        }

    def _get_online_member_list_by_id(self, list_id):
        list_id = self._to_int_or_false(list_id)
        if not list_id:
            return request.env["iem.church.member.list"]
        return self._get_online_member_lists().filtered(lambda rec: rec.id == list_id)[:1]

    def _search_eligible_members_for_list(self, member_list, query=None, limit=20):
        member_model = request.env["church.member"].sudo()
        domain = ([("id", "in", member_list.member_line_ids.mapped("member_id").ids)]
                  if member_list.predefined_list else list(member_list._website_member_domain()))
        cleaned_query = (query or "").strip()
        if cleaned_query:
            domain.extend([
                "|", "|", "|",
                ("first_name", "ilike", cleaned_query),
                ("last_name", "ilike", cleaned_query),
                ("name", "ilike", cleaned_query),
                ("iem_document_number", "ilike", cleaned_query),
            ])
        members = member_model.search(domain, limit=limit, order="last_name asc, first_name asc, id asc")
        existing_member_ids = set(member_list.member_line_ids.mapped("member_id").ids)
        return [
            {
                "id": member.id,
                "name": member.display_name,
                "already_added": member.id in existing_member_ids,
            }
            for member in members
        ]

    def _render_public_member_list_form(self, form=None, error=False, success=False):
        online_lists = self._get_online_member_lists()
        selected_list = self._get_online_member_list_by_id((form or {}).get("list_id"))
        selected_member = request.env["church.member"].sudo().browse(
            self._to_int_or_false((form or {}).get("member_id"))
        ).exists()
        online_lists_data = [self._serialize_online_list(member_list) for member_list in online_lists]
        values = {
            "error": error,
            "success": success,
            "success_name": (form or {}).get("member_name") or "",
            "form": form or {},
            "online_lists": online_lists,
            "online_lists_data": online_lists_data,
            "selected_member": selected_member,
            "selected_list": selected_list,
            "access_validated": bool(request.session.get(self._list_access_verified_key())),
        }
        return request.render("iem_church_management.church_member_list_public_form", values)

    def _get_weekly_attendance_reference_data(self):
        user_now = fields.Datetime.context_timestamp(
            request.env.user,
            datetime.utcnow(),
        )
        today = user_now.date()
        week_year, week_number, _weekday = today.isocalendar()
        attendance_model = request.env["iem.church.weekly.attendance"].sudo()
        current_week_vals = attendance_model.week_values_from_iso("%s-W%s" % (week_year, str(week_number).zfill(2)))
        return {
            "predios": request.env["iem.church.predio"].sudo().search([("active", "=", True)], order="name asc"),
            "redes": request.env["iem.church.red"].sudo().search([("active", "=", True)], order="name asc"),
            "discipulados": request.env["iem.church.discipulado"].sudo().search([("active", "=", True)], order="name asc"),
            "celulas": request.env["iem.church.celula"].sudo().search([("active", "=", True)], order="name asc"),
            "current_week_key": "%s-W%s" % (week_year, str(week_number).zfill(2)),
            "current_week_label": attendance_model.format_week_label_from_values(current_week_vals),
        }

    def _render_weekly_attendance_form(self, form=None, error=False, success=False):
        values = {
            "error": error,
            "success": success,
            "success_celula": (form or {}).get("celula_name") or "",
            "form": form or {},
            "access_validated": bool(request.session.get(self._weekly_attendance_access_verified_key())),
        }
        values.update(self._get_weekly_attendance_reference_data())
        return request.render("iem_church_management.church_weekly_attendance_public_form", values)

    def _weekly_attendance_access_is_valid(self):
        return self._session_access_is_valid(
            self._weekly_attendance_access_verified_key(),
            self._weekly_attendance_access_verified_at_key(),
        )

    def _list_access_is_valid(self):
        return self._session_access_is_valid(self._list_access_verified_key(), self._list_access_verified_at_key())

    def _parse_week_values(self, week_key):
        try:
            return request.env["iem.church.weekly.attendance"].sudo().week_values_from_iso(week_key)
        except Exception:
            return False

    def _serialize_weekly_attendance_line(self, line):
        return {
            "member_id": line.member_id.id,
            "member_name": line.member_id.display_name,
            "attended_celula": bool(line.attended_celula),
            "attended_discipulado": bool(line.attended_discipulado),
            "attended_culto": bool(line.attended_culto),
            "tithed": bool(line.tithed),
        }

    def _serialize_weekly_attendance_member(self, member):
        return {
            "member_id": member.id,
            "member_name": member.display_name,
            "attended_celula": False,
            "attended_discipulado": False,
            "attended_culto": False,
            "tithed": False,
        }

    def _serialize_weekly_attendance_status(self, discipulado, week_vals):
        celulas = request.env["iem.church.celula"].sudo().search(
            [("active", "=", True), ("discipulado_id", "=", discipulado.id)],
            order="name asc",
        )
        attendance_records = request.env["iem.church.weekly.attendance"].sudo().search(
            [
                ("celula_id", "in", celulas.ids),
                ("week_year", "=", week_vals["week_year"]),
                ("week_number", "=", week_vals["week_number"]),
            ]
        )
        completed_ids = set(attendance_records.mapped("celula_id").ids)
        lines = attendance_records.mapped("line_ids")
        return {
            "completed": [celula.display_name for celula in celulas if celula.id in completed_ids],
            "missing": [celula.display_name for celula in celulas if celula.id not in completed_ids],
            "total_attended_celula": len(lines.filtered("attended_celula")),
            "total_attended_culto": len(lines.filtered("attended_culto")),
            "total_attended_discipulado": len(lines.filtered("attended_discipulado")),
            "total_tithed": len(lines.filtered("tithed")),
        }

    @http.route(
        ["/church/registro"],
        type="http",
        auth="public",
        website=True,
        methods=["GET"],
        csrf=True,
    )
    def church_member_form(self, **kwargs):
        request.session[self._access_verified_key()] = False
        request.session[self._access_verified_at_key()] = 0
        return self._render_public_form(form=kwargs, success=kwargs.get("submitted") == "1")

    @http.route(
        ["/church/registro/validate_access"],
        type="http",
        auth="public",
        website=True,
        methods=["POST"],
        csrf=True,
    )
    def church_member_form_validate_access(self, **kwargs):
        return self._validate_access(
            kwargs.get("access_password"), self._access_verified_key(), self._access_verified_at_key()
        )

    @http.route(
        ["/church/registro/check_dni"],
        type="http",
        auth="public",
        website=True,
        methods=["POST"],
        csrf=True,
    )
    def church_member_form_check_dni(self, **kwargs):
        if not self._member_form_access_is_valid():
            return request.make_json_response({"ok": False, "message": "Valida nuevamente la clave de acceso."})
        identification_type_id = self._to_int_or_false(kwargs.get("iem_identification_type_id"))
        vat = (kwargs.get("vat") or "").strip()
        if not identification_type_id or not vat:
            return request.make_json_response(
                {"ok": False, "message": "Ingresa tipo y numero de identificacion."}
            )
        existing = self._find_existing_document(identification_type_id, vat)
        if existing:
            return request.make_json_response(
                {
                    "ok": False,
                    "message": "Ya existe el documento de identidad registrado. El formulario no sera guardado.",
                }
            )
        return request.make_json_response({"ok": True})

    @http.route(
        ["/church/registro/fetch_dni"],
        type="http",
        auth="public",
        website=True,
        methods=["POST"],
        csrf=True,
    )
    def church_member_form_fetch_dni(self, **kwargs):
        if not self._member_form_access_is_valid():
            return request.make_json_response({"ok": False, "message": "Valida nuevamente la clave de acceso."})
        identification_type_id = self._to_int_or_false(kwargs.get("iem_identification_type_id"))
        vat = (kwargs.get("vat") or "").strip()
        if not identification_type_id or not vat:
            return request.make_json_response(
                {"ok": False, "message": "Ingresa tipo y numero de identificacion."}
            )

        identification_type = request.env["iem.identification.type"].sudo().browse(identification_type_id)
        if not self._is_dni_type(identification_type):
            return request.make_json_response(
                {"ok": False, "message": "Selecciona un tipo de documento DNI."}
            )
        if not vat.isdigit() or len(vat) != 8:
            return request.make_json_response(
                {"ok": False, "message": "Ingresa un DNI valido de 8 digitos."}
            )

        try:
            first_name, last_name = request.env["church.member"].sudo()._fetch_dni_names(vat)
        except UserError as exc:
            return request.make_json_response({"ok": False, "message": str(exc)})
        return request.make_json_response({"ok": True, "first_name": first_name, "last_name": last_name})

    @http.route(
        ["/church/registro/submit"],
        type="http",
        auth="public",
        website=True,
        methods=["POST"],
        csrf=True,
    )
    def church_member_form_submit(self, **kwargs):
        form_values = dict(kwargs)
        settings = self._get_public_form_settings()

        # Honeypot: silently ignore spam submissions.
        if (kwargs.get("website") or "").strip():
            return request.redirect("/church/registro?submitted=1")

        # Simple rate limit per session.
        if self._submit_too_soon(self._rate_limit_key(), settings["rate_limit_seconds"]):
            return self._render_public_form(
                form=form_values,
                error=_("Por favor espera un momento antes de volver a enviar el formulario."),
            )

        password_error = self._check_access_password(kwargs.get("access_password"))
        if password_error:
            return self._render_public_form(form=form_values, error=password_error)
        if not self._member_form_access_is_valid():
            request.session[self._access_verified_key()] = False
            request.session[self._access_verified_at_key()] = 0
            return self._render_public_form(
                form=form_values,
                error=_("Primero valida la clave de acceso para continuar."),
            )

        first_name = (kwargs.get("first_name") or "").strip()
        last_name = (kwargs.get("last_name") or "").strip()
        if not first_name or not last_name:
            return self._render_public_form(
                form=form_values,
                error=_("Nombre y Apellido son obligatorios."),
            )

        identification_type_id = self._to_int_or_false(kwargs.get("iem_identification_type_id"))
        vat = (kwargs.get("vat") or "").strip()
        if not identification_type_id or not vat:
            return self._render_public_form(
                form=form_values,
                error=_("Tipo de identificacion y numero de documento son obligatorios."),
            )
        required_map = {
            "gender": _("Sexo"),
            "birth_date": _("Fecha de nacimiento"),
            "current_position": _("Cargo actual"),
        }
        scope_field = _POSITION_SCOPE_FIELDS.get((kwargs.get("current_position") or "").strip(), "celula_id")
        required_map[scope_field] = {
            "red_id": _("Red"), "discipulado_id": _("Discipulado"), "celula_id": _("Celula"),
        }[scope_field]
        missing_labels = []
        for key, label in required_map.items():
            raw_val = kwargs.get(key)
            if key.endswith("_id"):
                if not self._to_int_or_false(raw_val):
                    missing_labels.append(label)
            elif not (raw_val or "").strip():
                missing_labels.append(label)
        if missing_labels:
            return self._render_public_form(
                form=form_values,
                error=_("Faltan campos obligatorios: %s") % ", ".join(missing_labels),
            )
        member_fields = request.env["church.member"]._fields
        allowed_values = {
            "gender": set(member_fields["gender"].get_values(request.env)),
            "marital_status": set(member_fields["marital_status"].get_values(request.env)),
            "current_position": {value for value, _label in self._public_position_options()},
        }
        for key, allowed in allowed_values.items():
            value = (kwargs.get(key) or "").strip()
            if value and value not in allowed:
                return self._render_public_form(form=form_values, error=_("El valor elegido no es válido."))
        scope_values = self._get_position_scope_values(scope_field, self._to_int_or_false(kwargs.get(scope_field)))
        if not scope_values:
            return self._render_public_form(form=form_values, error=_("El valor elegido no es válido."))
        existing = self._find_existing_document(identification_type_id, vat)
        if existing:
            return self._render_public_form(
                form=form_values,
                error=_("Ya existe el documento de identidad registrado. El formulario no sera guardado."),
            )
        peru_country = request.env["res.country"].sudo().search([("code", "=", "PE")], limit=1)
        country_id = self._to_int_or_false(kwargs.get("country_id")) or (peru_country.id or False)

        image_file = False
        for uploaded in request.httprequest.files.getlist("image_1920"):
            if uploaded and uploaded.filename:
                image_file = uploaded
                break
        image_1920 = False
        if image_file and image_file.filename:
            if not (image_file.mimetype or "").startswith("image/"):
                return self._render_public_form(
                    form=form_values,
                    error=_("El archivo de imagen no es valido."),
                )
            try:
                image_bytes = image_file.read()
                processed = image_process(
                    image_bytes,
                    size=(1024, 1024),
                    verify_resolution=True,
                    quality=75,
                )
                image_1920 = BinaryBytes(processed) if processed else False
            except Exception:
                return self._render_public_form(
                    form=form_values,
                    error=_("No se pudo procesar la imagen. Usa una imagen valida."),
                )

        member_vals = {
            "first_name": first_name,
            "last_name": last_name,
            "iem_identification_type_id": identification_type_id,
            "iem_document_number": vat,
            "email": (kwargs.get("email") or "").strip().lower() or False,
            "iem_mobile": (kwargs.get("mobile") or "").strip() or False,
            "gender": (kwargs.get("gender") or "").strip() or False,
            "birth_date": (kwargs.get("birth_date") or "").strip() or False,
            "street": (kwargs.get("street") or "").strip() or False,
            "city": (kwargs.get("city") or "").strip() or False,
            "district": (kwargs.get("district") or "").strip() or False,
            "state_id": self._to_int_or_false(kwargs.get("state_id")),
            "zip": (kwargs.get("zip") or "").strip() or False,
            "country_id": country_id,
            **scope_values,
            "current_position": (kwargs.get("current_position") or "").strip() or "miembro",
            "baptism_date": (kwargs.get("baptism_date") or "").strip() or False,
            "spiritual_encounter_date": (kwargs.get("spiritual_encounter_date") or "").strip() or False,
            "marital_status": (kwargs.get("marital_status") or "").strip() or False,
            "is_member": True,
            "member_status": "active",
            "membership_date": fields.Date.today(),
            "image_1920": image_1920,
        }

        try:
            member = request.env["church.member"].sudo().create(member_vals)
        except (ValidationError, UserError) as exc:
            return self._render_public_form(form=form_values, error=str(exc))

        self._remember_submit(self._rate_limit_key())
        request.session[self._access_verified_key()] = False
        request.session[self._access_verified_at_key()] = 0
        return request.redirect("/church/registro?submitted=1&member_name=%s" % quote(member.display_name or member.name or ""))

    @http.route(
        ["/church/lista/registro"],
        type="http",
        auth="public",
        website=True,
        methods=["GET"],
        csrf=True,
    )
    def church_member_list_form(self, **kwargs):
        request.session[self._list_access_verified_key()] = False
        request.session[self._list_access_verified_at_key()] = 0
        return self._render_public_member_list_form(form=kwargs, success=kwargs.get("submitted") == "1")

    @http.route(
        ["/church/lista/registro/validate_access"],
        type="http",
        auth="public",
        website=True,
        methods=["POST"],
        csrf=True,
    )
    def church_member_list_form_validate_access(self, **kwargs):
        return self._validate_access(
            kwargs.get("access_password"), self._list_access_verified_key(), self._list_access_verified_at_key()
        )

    @http.route(
        ["/church/lista/registro/search_members"],
        type="http",
        auth="public",
        website=True,
        methods=["POST"],
        csrf=True,
    )
    def church_member_list_search_members(self, **kwargs):
        if not self._list_access_is_valid():
            return request.make_json_response({"ok": False, "message": "Valida nuevamente la clave de acceso."})
        member_list = self._get_online_member_list_by_id(kwargs.get("list_id"))
        if not member_list:
            return request.make_json_response(
                {"ok": False, "message": "Selecciona una lista válida."}
            )
        return request.make_json_response(
            {
                "ok": True,
                "members": self._search_eligible_members_for_list(member_list, kwargs.get("query")),
            }
        )

    @http.route(
        ["/church/lista/registro/member_values"],
        type="http", auth="public", website=True, methods=["POST"], csrf=True,
    )
    def church_member_list_member_values(self, **kwargs):
        if not self._list_access_is_valid():
            return request.make_json_response({"ok": False, "message": "Valida nuevamente la clave de acceso."})
        member_list = self._get_online_member_list_by_id(kwargs.get("list_id"))
        if not member_list or not member_list.predefined_list:
            return request.make_json_response({"ok": False, "message": "Lista no válida."})
        line = request.env["iem.church.member.list.line"].sudo().search([
            ("list_id", "=", member_list.id),
            ("member_id", "=", self._to_int_or_false(kwargs.get("member_id"))),
        ], limit=1)
        if not line:
            return request.make_json_response({"ok": False, "message": "El miembro no pertenece a esta lista."})
        return request.make_json_response({
            "ok": True,
            "extra_boolean": line.extra_boolean if member_list.show_boolean_extra else False,
            "extra_amount": line.extra_amount if member_list.show_amount_extra else 0,
            "extra_text": (line.extra_text or "") if member_list.show_text_extra else "",
            "has_image": bool(line.extra_image) if member_list.show_image_extra else False,
        })

    @http.route(
        ["/church/lista/registro/submit"],
        type="http",
        auth="public",
        website=True,
        methods=["POST"],
        csrf=True,
    )
    def church_member_list_form_submit(self, **kwargs):
        form_values = dict(kwargs)
        settings = self._get_public_form_settings()

        if (kwargs.get("website") or "").strip():
            return request.redirect("/church/lista/registro?submitted=1")

        if self._submit_too_soon(self._list_rate_limit_key(), settings["rate_limit_seconds"]):
            return self._render_public_member_list_form(
                form=form_values,
                error=_("Por favor espera un momento antes de volver a enviar el formulario."),
            )

        password_error = self._check_access_password(kwargs.get("access_password"))
        if password_error:
            return self._render_public_member_list_form(form=form_values, error=password_error)
        if not self._list_access_is_valid():
            request.session[self._list_access_verified_key()] = False
            request.session[self._list_access_verified_at_key()] = 0
            return self._render_public_member_list_form(
                form=form_values,
                error=_("Primero valida la clave de acceso para continuar."),
            )

        list_id = self._to_int_or_false(kwargs.get("list_id"))
        member_id = self._to_int_or_false(kwargs.get("member_id"))
        if not list_id or not member_id:
            return self._render_public_member_list_form(
                form=form_values,
                error=_("Lista y Miembro son obligatorios."),
            )

        member_list = self._get_online_member_list_by_id(list_id)
        if not member_list:
            return self._render_public_member_list_form(
                form=form_values,
                error=_("La lista seleccionada no está habilitada para registro online."),
            )

        if not member_list.predefined_list and member_list.vacancies > 0 and member_list.member_count >= member_list.vacancies:
            return self._render_public_member_list_form(
                form=form_values,
                error=_("Vacantes agotadas."),
            )

        member = request.env["church.member"].sudo().browse(member_id).exists()
        if not member:
            return self._render_public_member_list_form(
                form=form_values,
                error=_("El miembro seleccionado no existe."),
            )

        eligibility_domain = list(member_list._website_member_domain()) + [("id", "=", member.id)]
        if not member_list.predefined_list and not request.env["church.member"].sudo().search_count(eligibility_domain):
            return self._render_public_member_list_form(
                form=form_values,
                error=_("El miembro no cumple las condiciones de la lista seleccionada."),
            )

        existing_line = request.env["iem.church.member.list.line"].sudo().search(
            [("list_id", "=", member_list.id), ("member_id", "=", member.id)],
            limit=1,
        )
        if member_list.predefined_list and not existing_line:
            return self._render_public_member_list_form(
                form=form_values, error=_("El miembro no pertenece a esta lista."),
            )
        if existing_line and not member_list.predefined_list:
            return self._render_public_member_list_form(
                form=form_values,
                error=_("El miembro ya fue agregado a esta lista."),
            )

        extra_vals = {}
        if member_list.show_boolean_extra:
            raw_boolean = (kwargs.get("extra_boolean") or "").strip().lower()
            if raw_boolean not in {"true", "false"}:
                return self._render_public_member_list_form(
                    form=form_values,
                    error=_("El campo %s es obligatorio.") % (member_list.boolean_extra_label or _("Si/No")),
                )
            extra_vals["extra_boolean"] = raw_boolean == "true"
        if member_list.show_amount_extra:
            raw_amount = (kwargs.get("extra_amount") or "").strip()
            if not raw_amount:
                return self._render_public_member_list_form(
                    form=form_values,
                    error=_("El campo %s es obligatorio.") % (member_list.amount_extra_label or _("Monto")),
                )
            try:
                extra_vals["extra_amount"] = float(raw_amount)
            except ValueError:
                return self._render_public_member_list_form(
                    form=form_values,
                    error=_("El campo %s debe ser numérico.") % (member_list.amount_extra_label or _("Monto")),
                )
        if member_list.show_text_extra:
            raw_text = (kwargs.get("extra_text") or "").strip()
            if not raw_text:
                return self._render_public_member_list_form(
                    form=form_values,
                    error=_("El campo %s es obligatorio.") % (member_list.text_extra_label or _("Notas")),
                )
            extra_vals["extra_text"] = raw_text
        if member_list.show_image_extra:
            image_file = False
            for uploaded in request.httprequest.files.getlist("extra_image"):
                if uploaded and uploaded.filename:
                    image_file = uploaded
                    break
            if not image_file and not (member_list.predefined_list and existing_line.extra_image):
                return self._render_public_member_list_form(
                    form=form_values,
                    error=_("El campo Imagen es obligatorio."),
                )
            if image_file:
                if not (image_file.mimetype or "").startswith("image/"):
                    return self._render_public_member_list_form(
                        form=form_values,
                        error=_("El archivo de imagen no es válido."),
                    )
                try:
                    image_bytes = image_file.read()
                    processed = image_process(
                        image_bytes,
                        size=(1024, 1024),
                        verify_resolution=True,
                        quality=75,
                    )
                    extra_vals["extra_image"] = BinaryBytes(processed) if processed else False
                except Exception:
                    return self._render_public_member_list_form(
                        form=form_values,
                        error=_("No se pudo procesar la imagen. Usa una imagen válida."),
                    )
                if not extra_vals.get("extra_image"):
                    return self._render_public_member_list_form(
                        form=form_values,
                        error=_("No se pudo procesar la imagen. Usa una imagen válida."),
                    )

        vals = {
            "list_id": member_list.id,
            "member_id": member.id,
            "source": "manual",
            **extra_vals,
        }
        try:
            if member_list.predefined_list:
                existing_line.write(extra_vals)
            else:
                request.env["iem.church.member.list.line"].sudo().create(vals)
        except (ValidationError, UserError) as exc:
            return self._render_public_member_list_form(form=form_values, error=str(exc))

        self._remember_submit(self._list_rate_limit_key())
        request.session[self._list_access_verified_key()] = False
        request.session[self._list_access_verified_at_key()] = 0
        return request.redirect("/church/lista/registro?submitted=1&updated=%s&member_name=%s" % ("1" if member_list.predefined_list else "0", quote(member.display_name or member.name or "")))

    @http.route(
        ["/church/asistencia/registro"],
        type="http",
        auth="public",
        website=True,
        methods=["GET"],
        csrf=True,
    )
    def church_weekly_attendance_form(self, **kwargs):
        request.session[self._weekly_attendance_access_verified_key()] = False
        request.session[self._weekly_attendance_access_verified_at_key()] = 0
        return self._render_weekly_attendance_form(form=kwargs, success=kwargs.get("submitted") == "1")

    @http.route(
        ["/church/asistencia/registro/validate_access"],
        type="http",
        auth="public",
        website=True,
        methods=["POST"],
        csrf=True,
    )
    def church_weekly_attendance_validate_access(self, **kwargs):
        return self._validate_access(
            kwargs.get("access_password"),
            self._weekly_attendance_access_verified_key(),
            self._weekly_attendance_access_verified_at_key(),
        )

    @http.route(
        ["/church/asistencia/registro/load"],
        type="http",
        auth="public",
        website=True,
        methods=["POST"],
        csrf=True,
    )
    def church_weekly_attendance_load(self, **kwargs):
        if not self._weekly_attendance_access_is_valid():
            return request.make_json_response(
                {"ok": False, "message": "Primero valida la clave de acceso para continuar."}
            )

        celula_id = self._to_int_or_false(kwargs.get("celula_id"))
        week_vals = self._parse_week_values(kwargs.get("week_key"))
        if not celula_id or not week_vals:
            return request.make_json_response({"ok": False, "message": "Selecciona una célula y semana válidas."})

        celula = request.env["iem.church.celula"].sudo().browse(celula_id).exists()
        if not celula:
            return request.make_json_response({"ok": False, "message": "La célula seleccionada no existe."})

        attendance_model = request.env["iem.church.weekly.attendance"].sudo()
        attendance = attendance_model.search(
            [
                ("celula_id", "=", celula.id),
                ("week_year", "=", week_vals["week_year"]),
                ("week_number", "=", week_vals["week_number"]),
            ],
            limit=1,
        )
        if attendance:
            existing = True
            lines = [self._serialize_weekly_attendance_line(line) for line in attendance.line_ids.sorted("member_name")]
        else:
            existing = False
            members = request.env["church.member"].sudo().search(
                [
                    ("celula_id", "=", celula.id),
                    ("member_status", "=", "active"),
                ],
                order="last_name asc, first_name asc, id asc",
            )
            lines = [self._serialize_weekly_attendance_member(member) for member in members]

        return request.make_json_response(
            {
                "ok": True,
                "existing": existing,
                "guest_count": attendance.guest_count if attendance and attendance.guest_count_known else None,
                "meeting_cancelled": bool(attendance and attendance.meeting_state == "cancelled"),
                "label": attendance_model.format_week_label_from_values(week_vals),
                "leader": celula.lider_id.name or "",
                "discipulado": celula.discipulado_id.display_name or "",
                "report_date": week_vals["week_end"].strftime("%d/%m"),
                "lines": lines,
            }
        )

    @http.route(
        ["/church/asistencia/registro/discipulado_status"],
        type="http",
        auth="public",
        website=True,
        methods=["POST"],
        csrf=True,
    )
    def church_weekly_attendance_discipulado_status(self, **kwargs):
        if not self._weekly_attendance_access_is_valid():
            return request.make_json_response(
                {"ok": False, "message": "Primero valida la clave de acceso para continuar."}
            )

        discipulado_id = self._to_int_or_false(kwargs.get("discipulado_id"))
        week_vals = self._parse_week_values(kwargs.get("week_key"))
        if not discipulado_id or not week_vals:
            return request.make_json_response({"ok": False, "message": "Selecciona discipulado y semana."})

        discipulado = request.env["iem.church.discipulado"].sudo().browse(discipulado_id).exists()
        if not discipulado:
            return request.make_json_response({"ok": False, "message": "El discipulado seleccionado no existe."})

        status = self._serialize_weekly_attendance_status(discipulado, week_vals)
        return request.make_json_response(
            {
                "ok": True,
                "week_label": request.env["iem.church.weekly.attendance"].sudo().format_week_label_from_values(week_vals),
                "completed": status["completed"],
                "missing": status["missing"],
                "total_attended_celula": status["total_attended_celula"],
                "total_attended_culto": status["total_attended_culto"],
                "total_attended_discipulado": status["total_attended_discipulado"],
                "total_tithed": status["total_tithed"],
            }
        )

    @http.route(
        ["/church/asistencia/registro/submit"],
        type="http",
        auth="public",
        website=True,
        methods=["POST"],
        csrf=True,
    )
    def church_weekly_attendance_submit(self, **kwargs):
        form_values = dict(kwargs)
        settings = self._get_public_form_settings()

        if (kwargs.get("website") or "").strip():
            return request.redirect("/church/asistencia/registro?submitted=1")

        if self._submit_too_soon(self._weekly_attendance_rate_limit_key(), settings["rate_limit_seconds"]):
            return self._render_weekly_attendance_form(
                form=form_values,
                error=_("Por favor espera un momento antes de volver a enviar el formulario."),
            )

        password_error = self._check_access_password(kwargs.get("access_password"))
        if password_error:
            return self._render_weekly_attendance_form(form=form_values, error=password_error)
        if not self._weekly_attendance_access_is_valid():
            request.session[self._weekly_attendance_access_verified_key()] = False
            request.session[self._weekly_attendance_access_verified_at_key()] = 0
            return self._render_weekly_attendance_form(
                form=form_values,
                error=_("Primero valida la clave de acceso para continuar."),
            )

        celula_id = self._to_int_or_false(kwargs.get("celula_id"))
        week_vals = self._parse_week_values(kwargs.get("week_key"))
        celula = request.env["iem.church.celula"].sudo().browse(celula_id).exists()
        if not celula or not week_vals:
            return self._render_weekly_attendance_form(
                form=form_values,
                error=_("Selecciona una célula y semana válidas."),
            )

        attendance_model = request.env["iem.church.weekly.attendance"].sudo()
        attendance = attendance_model.search(
            [
                ("celula_id", "=", celula.id),
                ("week_year", "=", week_vals["week_year"]),
                ("week_number", "=", week_vals["week_number"]),
            ],
            limit=1,
        )
        raw_guests = (kwargs.get("guest_count") or "").strip()
        cancelled = kwargs.get("meeting_cancelled") == "on"
        if raw_guests and (not raw_guests.isdecimal() or len(raw_guests) > 9):
            return self._render_weekly_attendance_form(
                form=form_values, error=_("Ingresa una cantidad de invitados válida."),
            )
        try:
            with request.env.cr.savepoint():
                if not attendance:
                    attendance = attendance_model.create({
                        "celula_id": celula.id, **week_vals, "meeting_state": "draft",
                    })

                historical = attendance.meeting_state == "legacy"
                if historical and cancelled:
                    raise ValidationError(_("Las semanas históricas no se pueden cancelar desde este formulario."))
                for line in attendance.line_ids:
                    member_key = str(line.member_id.id)
                    if kwargs.get("listed_member_%s" % member_key) != "1":
                        continue
                    values = {
                        "attended_discipulado": kwargs.get("attended_discipulado_%s" % member_key) == "on",
                        "attended_culto": kwargs.get("attended_culto_%s" % member_key) == "on",
                        "tithed": kwargs.get("tithed_%s" % member_key) == "on",
                    }
                    if not cancelled:
                        values.update({
                            "attended_celula": kwargs.get("attended_celula_%s" % member_key) == "on",
                            "absence_known": not historical,
                        })
                    line.write(values)
                attendance.write({
                    "meeting_state": "legacy" if historical else ("cancelled" if cancelled else "held"),
                    "guest_count_known": bool(raw_guests) and not cancelled,
                    "guest_count": int(raw_guests) if raw_guests and not cancelled else 0,
                })
        except (ValidationError, UserError) as exc:
            return self._render_weekly_attendance_form(form=form_values, error=str(exc))

        self._remember_submit(self._weekly_attendance_rate_limit_key())
        request.session[self._weekly_attendance_access_verified_key()] = False
        request.session[self._weekly_attendance_access_verified_at_key()] = 0
        return request.redirect("/church/asistencia/registro?submitted=1&celula_name=%s" % quote(celula.display_name or celula.name or ""))
