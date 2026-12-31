import io
import re
import zipfile
from collections import defaultdict, deque
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged

from odoo.addons.iem_church_management.controllers.registro import IemChurchWebsite


class IemScopeMixin:
    @classmethod
    def _setup_scope(cls):
        cls.predio = cls.env["iem.church.predio"].create({"name": "Predio prueba"})
        cls.other_predio = cls.env["iem.church.predio"].create({"name": "Otro predio"})
        cls.red = cls.env["iem.church.red"].create({"name": "Red prueba", "predio_id": cls.predio.id})
        cls.discipulado = cls.env["iem.church.discipulado"].create({"name": "Discipulado prueba", "red_id": cls.red.id})
        cls.scope = {"predio_id": cls.predio.id, "red_id": cls.red.id, "discipulado_id": cls.discipulado.id}

    @classmethod
    def _user(cls, login, group, position):
        user = new_test_user(cls.env, login=login, groups=f"base.group_user,iem_church_management.{group}")
        member = cls.env["church.member"].create({
            "partner_id": user.partner_id.id,
            "first_name": login.title(),
            "last_name": "Prueba",
            "current_position": position,
            **cls.scope,
        })
        return user, member

    def _member(self, first_name, **vals):
        return self.env["church.member"].create({"first_name": first_name, "last_name": "Prueba", **self.scope, **vals})


@tagged("post_install", "-at_install")
class TestChurchSecurity(IemScopeMixin, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_scope()
        cls.discipulador, cls.discipulador_member = cls._user("disc", "group_iem_discipulador", "discipulador")
        cls.pastor, cls.pastor_member = cls._user("pastor", "group_iem_pastor", "pastor")

    def test_discipulador_cannot_promote_self(self):
        with self.assertRaises(AccessError):
            self.discipulador_member.with_user(self.discipulador).current_position = "pastor_gobierno"
        self.assertFalse(self.discipulador.has_group("iem_church_management.group_iem_pastor_gobierno"))

    def test_cannot_assign_position_above_own(self):
        member = self._member("Juan")
        with self.assertRaises(AccessError):
            member.with_user(self.pastor).current_position = "pastor_gobierno"
        member.with_user(self.pastor).current_position = "discipulador"
        self.assertEqual(member.current_position, "discipulador")

    def test_cannot_demote_higher_position(self):
        with self.assertRaises(AccessError):
            self.pastor_member.with_user(self.discipulador).current_position = "miembro"

    def test_cannot_widen_own_scope(self):
        with self.assertRaises(AccessError):
            self.discipulador.partner_id.with_user(self.discipulador).predio_id = self.other_predio
        with self.assertRaises(AccessError):
            self.pastor.partner_id.with_user(self.discipulador).discipulado_id = False

    def test_discipulador_cannot_grant_access(self):
        member = self._member("Ana", email="ana@example.com")
        with self.assertRaises(AccessError):
            member.with_user(self.discipulador).action_grant_access()

    def test_pastor_cannot_grant_access_above_own_level(self):
        member = self._member("Luis", email="luis@example.com", current_position="pastor_gobierno")
        with self.assertRaises(AccessError):
            member.with_user(self.pastor).action_grant_access()

    def test_grant_access_does_not_take_over_existing_login(self):
        admin = self.env.ref("base.user_admin")
        member = self._member("Copia", email=admin.login, current_position="discipulador")
        with self.assertRaises(UserError):
            member.action_grant_access()
        self.assertNotEqual(admin.partner_id, member.partner_id)
        self.assertTrue(admin.has_group("base.group_system"))

    def test_grant_access_creates_internal_user(self):
        member = self._member("Rosa", email="rosa@example.com", current_position="discipulador")
        member.with_user(self.pastor).action_grant_access()
        user = member.partner_id.user_ids
        self.assertTrue(user.has_group("iem_church_management.group_iem_discipulador"))
        self.assertFalse(user.has_group("iem_church_management.group_iem_pastor"))

    def test_grant_access_copies_member_data(self):
        member = self._member(
            "Rosa Elena", email="Rosa.Elena@Example.com", iem_mobile="987654321", current_position="discipulador"
        )
        self.assertEqual(member.name, "Prueba, Rosa Elena")
        member.partner_id.write({"lang": "en_US", "tz": False})
        pastor = self.pastor.with_context(lang="es_PE")
        pastor.tz = "America/Lima"
        member.with_user(pastor).action_grant_access()
        user = member.partner_id.user_ids
        self.assertEqual(len(user), 1)
        self.assertEqual(user.login, "rosa.elena@example.com")
        self.assertEqual(user.email, "Rosa.Elena@Example.com")
        self.assertEqual(user.name, "Prueba, Rosa Elena")
        self.assertEqual(user.iem_greeting_name, "Rosa Elena")
        self.assertEqual(user.tz, "America/Lima")
        self.assertEqual(user.phone, "987654321")
        if "es_PE" in dict(self.env["res.lang"].get_installed()):
            self.pastor.lang = "es_PE"
            other = self._member("Eva", email="eva@example.com", current_position="discipulador")
            other.partner_id.lang = "en_US"
            other.with_user(self.pastor).action_grant_access()
            self.assertEqual(other.partner_id.user_ids.lang, "es_PE")

    def test_emails_do_not_mention_odoo(self):
        member = self._member("Marta", email="marta@example.com", current_position="discipulador")
        member.with_user(self.pastor).action_grant_access()
        user = member.partner_id.user_ids
        for xmlid in ("auth_signup.set_password_email", "auth_signup.mail_template_user_signup_account_created"):
            body = self.env.ref(xmlid)._render_field("body_html", user.ids)[user.id]
            self.assertIn("IEM Cielos Abiertos", body)
            self.assertNotIn("Redimidos", body)
            self.assertNotIn("Odoo", body)
        mail = user._notify_security_setting_update("Aviso", "Se cambió la contraseña", suggest_2fa=True)
        self.assertIn("Estimado(a) Marta", mail.body_html)
        self.assertNotIn("odoo", mail.body_html.lower())
        layout = self.env["mail.render.mixin"]._render_encapsulate(
            "mail.mail_notification_layout",
            "<p>Hola</p>",
            add_context={"subtitles": ["Welcome to Odoo", user.name], "email_notification_force_header": True},
            context_record=user,
        )
        self.assertIn("IEM Cielos Abiertos", layout)
        self.assertNotIn("Welcome to Odoo", layout)

    def test_sync_links_existing_user_by_email(self):
        user = new_test_user(self.env, login="pramos", email="Pedro.Ramos@Example.com", groups="base.group_user")
        old_partner = user.partner_id
        member = self._member("Pedro", email="pedro.ramos@example.com", current_position="discipulador")
        member.with_user(self.pastor).action_sync_access()
        Users = self.env["res.users"].with_context(active_test=False)
        self.assertEqual(Users.search([("email", "=ilike", "pedro.ramos@example.com")]), user)
        self.assertEqual(user.partner_id, member.partner_id)
        self.assertEqual(user.login, "pramos")
        self.assertTrue(user.has_group("iem_church_management.group_iem_discipulador"))
        self.assertFalse(old_partner.active)

    def test_sync_does_not_take_another_members_user(self):
        other = self._member("Otro", email="otro@example.com", current_position="discipulador")
        other.with_user(self.pastor).action_grant_access()
        member = self._member("Copia", email="OTRO@example.com", current_position="discipulador")
        with self.assertRaises(UserError):
            member.with_user(self.pastor).action_sync_access()
        self.assertEqual(other.partner_id.user_ids.partner_id, other.partner_id)

    def test_grant_access_needs_position_and_opens_user(self):
        member = self._member("Sin", email="sin@example.com", current_position="miembro")
        with self.assertRaises(UserError):
            member.action_grant_access()
        member.current_position = "discipulador"
        action = member.action_grant_access()
        self.assertEqual(action["res_id"], member.partner_id.user_ids.id)

    def test_backend_contact_is_not_member_by_default(self):
        self.assertFalse(self.env["res.partner"].create({"name": "Proveedor"}).is_member)

    def test_confirmed_contribution_is_locked(self):
        contribution_type = self.env["iem.financial.contribution.type"].create({"name": "Diezmo prueba"})
        contribution = self.env["iem.financial.contribution"].create({
            "member_id": self.pastor_member.id,
            "contribution_type_id": contribution_type.id,
            "amount": 100,
        })
        contribution.action_confirm()
        as_pastor = contribution.with_user(self.pastor)
        with self.assertRaises(UserError):
            as_pastor.amount = 1
        with self.assertRaises(UserError):
            as_pastor.action_set_draft()
        with self.assertRaises(UserError):
            as_pastor.unlink()
        as_pastor.action_cancel()
        self.assertEqual(contribution.state, "cancelled")

    def test_course_capacity(self):
        curso = self.env["academia.cursos"].create({"name": "Curso prueba"})
        inscripcion = self.env["academia.inscripcion"].create({
            "name": "Inscripción", "curso_id": curso.id, "amount": 0, "capacity": 1,
        })
        Line = self.env["academia.inscripcion.member"]
        Line.create({"inscripcion_id": inscripcion.id, "member_id": self.pastor_member.id})
        with self.assertRaises(ValidationError):
            Line.create({"inscripcion_id": inscripcion.id, "member_id": self.discipulador_member.id})

    def test_financial_report_keeps_currencies_apart(self):
        usd, pen = self.env.ref("base.USD"), self.env.ref("base.PEN")
        (usd | pen).active = True
        contribution_type = self.env["iem.financial.contribution.type"].create({"name": "Ofrenda prueba"})
        Contribution = self.env["iem.financial.contribution"]
        for amount, currency in ((100, pen), (50, pen), (30, usd)):
            Contribution.create({
                "member_id": self.pastor_member.id,
                "contribution_type_id": contribution_type.id,
                "amount": amount,
                "currency_id": currency.id,
                "registration_date": "2026-03-10",
            }).action_confirm()
        report = self.env["iem.financial.contribution.report.mixin"]
        payload = report._get_report_payload(2026, contribution_type_ids=contribution_type.ids)
        totals = {section["currency"]: section["total_amount"] for section in payload["sections"]}
        self.assertEqual(totals, {pen: 150, usd: 30})
        self.assertEqual(payload["member_count"], 1)
        action = report._export_payload_to_xlsx(payload)
        attachment = self.env["ir.attachment"].browse(int(action["url"].split("/")[3].split("?")[0]))
        with zipfile.ZipFile(io.BytesIO(attachment.raw.content)) as workbook:
            self.assertIn(b"USD", workbook.read("xl/workbook.xml"))

    def test_vacancies(self):
        member_list = self.env["iem.church.member.list"].create({"name": "Lista prueba", "vacancies": 1})
        Line = self.env["iem.church.member.list.line"]
        Line.create({"list_id": member_list.id, "member_id": self.pastor_member.id})
        with self.assertRaises(UserError):
            Line.create({"list_id": member_list.id, "member_id": self.discipulador_member.id})

    def test_export_keeps_formulas_as_text(self):
        member = self._member("=HYPERLINK(1)")
        action = self.env["church.member"]._export_basic_list_xlsx(member)
        attachment = self.env["ir.attachment"].browse(int(action["url"].split("/")[3].split("?")[0]))
        with zipfile.ZipFile(io.BytesIO(attachment.raw.content)) as workbook:
            sheet = workbook.read("xl/worksheets/sheet1.xml")
        self.assertNotIn(b"<f>", sheet)


@tagged("post_install", "-at_install")
class TestChurchLevels(IemScopeMixin, TransactionCase):
    """Each user sees and changes only their level, and may hand members over to another place."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_scope()
        cls.pastor, cls.pastor_member = cls._user("pastor", "group_iem_pastor", "pastor")
        cls.discipulador, _member = cls._user("disc", "group_iem_discipulador", "discipulador")
        cls.other_red = cls.env["iem.church.red"].create({"name": "Otra red", "predio_id": cls.other_predio.id})
        cls.other_discipulado = cls.env["iem.church.discipulado"].create(
            {"name": "Otro discipulado", "red_id": cls.other_red.id}
        )
        cls.other_scope = {
            "predio_id": cls.other_predio.id, "red_id": cls.other_red.id, "discipulado_id": cls.other_discipulado.id,
        }
        Member = cls.env["church.member"]
        cls.mine = Member.create({"first_name": "Mío", "last_name": "Prueba", **cls.scope})
        cls.foreign = Member.create({"first_name": "Ajeno", "last_name": "Prueba", **cls.other_scope})
        tithe = cls.env["iem.financial.contribution.type"].create({"name": "Diezmo de prueba"})
        cls.contributions = cls.env["iem.financial.contribution"].create([
            {"member_id": member.id, "contribution_type_id": tithe.id, "amount": 10} for member in (cls.mine, cls.foreign)
        ])
        cls.shared_list = cls.env["iem.church.member.list"].create({"name": "Lista general", "visibility": "public"})
        cls.lines = cls.env["iem.church.member.list.line"].create([
            {"list_id": cls.shared_list.id, "member_id": member.id} for member in (cls.mine, cls.foreign)
        ])

    def _visible(self, records, user):
        return records.with_user(user).search([("id", "in", records.ids)], order="id").with_env(self.env)

    def test_only_own_level_is_visible(self):
        both = self.mine | self.foreign
        for user in (self.pastor, self.discipulador):
            self.assertEqual(self._visible(both, user), self.mine)
            self.assertEqual(self._visible(both.partner_id, user), self.mine.partner_id)
            self.assertEqual(self._visible(self.lines, user), self.lines[0])
        self.assertEqual(self._visible(self.contributions, self.pastor), self.contributions[0])

    def test_other_levels_cannot_be_changed(self):
        with self.assertRaises(AccessError):
            self.foreign.partner_id.with_user(self.pastor).iem_mobile = "1"
        with self.assertRaises(AccessError):
            self.other_red.with_user(self.pastor).name = "Cambiada"
        with self.assertRaises(AccessError):
            self.pastor.partner_id.with_user(self.discipulador).email = "otro@example.com"
        with self.assertRaises(UserError):
            self.shared_list.with_user(self.pastor).name = "Cambiada"
        with self.assertRaises(UserError):
            self.shared_list.with_user(self.pastor).unlink()

    def test_scope_check_ignores_client_context(self):
        Member = self.env["church.member"].with_user(self.pastor).with_context(skip_scope_check=True)
        with self.assertRaises(UserError):
            Member.create({"first_name": "Nuevo", "last_name": "Prueba", **self.other_scope})

    def test_hand_over_to_another_red(self):
        for user in (self.pastor, self.discipulador):
            member = self._member("Viajero")
            result = member.with_user(user).web_save(self.other_scope, {"red_id": {}})
            self.assertEqual(result[0]["red_id"], self.other_red.id)
            self.env.invalidate_all()
            self.assertEqual(member.partner_id.red_id, self.other_red)
            self.assertFalse(self._visible(member, user))
        self.mine.with_user(self.pastor).write(self.other_scope)
        self.env.invalidate_all()
        self.assertFalse(self._visible(self.contributions, self.pastor))
        self.assertFalse(self._visible(self.lines, self.pastor))

    def test_hand_over_needs_a_destination(self):
        with self.assertRaises(UserError):
            self.mine.with_user(self.pastor).write({"red_id": False, "discipulado_id": False})

    def test_user_moved_to_another_red(self):
        both = self.mine | self.foreign
        self.assertEqual(self._visible(both, self.pastor), self.mine)
        self.pastor_member.write(self.other_scope)
        self.env.invalidate_all()
        self.assertEqual(self._visible(both, self.pastor), self.foreign)

    def test_pastor_without_red_sees_nobody(self):
        self.env["church.member"].create({"first_name": "Suelto", "last_name": "Prueba"})
        user = new_test_user(
            self.env, login="sinred", groups="base.group_user,iem_church_management.group_iem_pastor"
        )
        self.assertFalse(self.env["church.member"].with_user(user).search([]))

    def test_academy_shows_only_own_students(self):
        curso = self.env["academia.cursos"].create({"name": "Curso de prueba"})
        materia = self.env["academia.materia"].create({"name": "Materia", "curso_id": curso.id})
        clase = self.env["academia.materia.clase"].create({"name": "Clase 1", "materia_id": materia.id})
        inscripcion = self.env["academia.inscripcion"].create({
            "name": "Ciclo de prueba", "curso_id": curso.id, "amount": 0, "capacity": 2,
            "line_ids": [(0, 0, {"member_id": member.id}) for member in (self.mine, self.foreign)],
        })
        as_pastor = inscripcion.with_user(self.pastor)
        self.env.invalidate_all()
        self.assertEqual(as_pastor.line_ids.member_id, self.mine)
        self.assertEqual(self._visible(inscripcion.line_ids, self.pastor).member_id, self.mine)
        with self.assertRaises(ValidationError):
            as_pastor.write({"line_ids": [(0, 0, {"member_id": self._member("Tercero").id})]})
        with self.assertRaises(UserError):
            as_pastor.unlink()
        as_pastor.action_close_enrollment()
        asistencia = self.env["academia.asistencia"].with_user(self.pastor).create(
            {"inscripcion_id": inscripcion.id, "materia_id": materia.id, "clase_id": clase.id}
        )
        self.env.invalidate_all()
        self.assertEqual(asistencia.sudo().line_ids.member_id, self.mine | self.foreign)
        self.assertEqual(self._visible(asistencia.sudo().line_ids, self.pastor).member_id, self.mine)
        asistencia.line_ids.present = True
        with self.assertRaises(UserError):
            asistencia.unlink()

    def test_hidden_members_take_up_vacancies(self):
        self.shared_list.vacancies = 2
        member = self._member("Nuevo")
        with self.assertRaises(UserError):
            self.env["iem.church.member.list.line"].with_user(self.pastor).create(
                {"list_id": self.shared_list.id, "member_id": member.id}
            )


@tagged("post_install", "-at_install")
class TestPublicForms(IemScopeMixin, HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_scope()
        cls.celula = cls.env["iem.church.celula"].create({"name": "Célula prueba", "discipulado_id": cls.discipulado.id})
        cls.dni_type = cls.env["iem.identification.type"].create({"name": "DNI", "l10n_pe_vat_code": "1"})
        cls.env["ir.config_parameter"].set_str("iem.public_member_form_password", "secreta")

    def _csrf(self):
        page = self.url_open("/church/registro").text
        return re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page).group(1)

    def _post(self, path, **data):
        return self.url_open(path, data=data)

    def _submit(self, csrf, **extra):
        data = {
            "csrf_token": csrf,
            "access_password": "secreta",
            "first_name": "Pedro",
            "last_name": "Prueba",
            "iem_identification_type_id": self.dni_type.id,
            "vat": "12345678",
            "gender": "male",
            "birth_date": "1990-01-01",
            "predio_id": self.predio.id,
            "red_id": self.red.id,
            "discipulado_id": self.discipulado.id,
            "celula_id": self.celula.id,
            **extra,
        }
        return self._post("/church/registro/submit", **data)

    def test_dni_routes_need_access(self):
        csrf = self._csrf()
        for route in ("/church/registro/fetch_dni", "/church/registro/check_dni"):
            payload = self._post(route, csrf_token=csrf, iem_identification_type_id=self.dni_type.id, vat="12345678").json()
            self.assertFalse(payload["ok"], route)

    def test_wrong_and_missing_password(self):
        csrf = self._csrf()
        self.assertFalse(self._post("/church/registro/validate_access", csrf_token=csrf, access_password="mala").json()["ok"])
        self.env["ir.config_parameter"].set_str("iem.public_member_form_password", "")
        self.assertFalse(self._post("/church/registro/validate_access", csrf_token=csrf, access_password="").json()["ok"])

    def test_public_form_position_limit(self):
        csrf = self._csrf()
        self.assertTrue(self._post("/church/registro/validate_access", csrf_token=csrf, access_password="secreta").json()["ok"])
        self._submit(csrf, current_position="pastor_gobierno")
        self.assertFalse(self.env["church.member"].search([("iem_document_number", "=", "12345678")]))
        self._submit(csrf, current_position="pastor")
        member = self.env["church.member"].search([("iem_document_number", "=", "12345678")])
        self.assertEqual(member.current_position, "pastor")
        self.assertTrue(member.is_member)

    def test_public_form_position_scope(self):
        """Each position is asked for one thing; everything above it is filled in."""
        Member = self.env["church.member"]
        cases = [
            ("pastor", "red_id", self.red, self.red, False, False),
            ("discipulador", "discipulado_id", self.discipulado, self.red, self.discipulado, False),
            ("lider_celula", "celula_id", self.celula, self.red, self.discipulado, self.celula),
        ]
        for number, (position, field, record, red, discipulado, celula) in enumerate(cases):
            vat = f"4000000{number}"
            empty = {"predio_id": "", "red_id": "", "discipulado_id": "", "celula_id": ""}
            for values in (empty, {**empty, field: record.id}):
                csrf = self._csrf()
                self._post("/church/registro/validate_access", csrf_token=csrf, access_password="secreta")
                with patch.object(IemChurchWebsite, "_submit_too_soon", return_value=False):
                    self._submit(csrf, current_position=position, vat=vat, **values)
                member = Member.search([("iem_document_number", "=", vat)])
                self.assertEqual(bool(member), bool(values[field]), position)
            self.assertEqual(member.predio_id, self.predio)
            self.assertEqual(member.red_id, red)
            self.assertEqual(member.discipulado_id, discipulado or self.env["iem.church.discipulado"])
            self.assertEqual(member.celula_id, celula or self.env["iem.church.celula"])

    def test_wrong_passwords_block_only_that_visitor(self):
        registro = "odoo.addons.iem_church_management.controllers.registro"

        def validate(password, address):
            data = {"csrf_token": csrf, "access_password": password}
            headers = {"CF-Connecting-IP": address} if address else {}
            return self.url_open("/church/registro/validate_access", data=data, headers=headers).json()["ok"]

        csrf = self._csrf()
        with patch(f"{registro}._MAX_FAILED_ATTEMPTS", 2), patch(f"{registro}._failed_attempts", defaultdict(deque)):
            for _attempt in range(2):
                self.assertFalse(validate("mala", "203.0.113.1"))
            self.assertFalse(validate("secreta", "203.0.113.1"))
            self.assertTrue(validate("secreta", "203.0.113.2"))
            self.assertTrue(validate("secreta", None))
            self.assertTrue(validate("secreta", "no es una direccion"))

    def test_submissions_limited_per_ip(self):
        registro = "odoo.addons.iem_church_management.controllers.registro"
        with patch(f"{registro}._MAX_SUBMISSIONS_PER_IP", 1), patch(f"{registro}._submissions", defaultdict(deque)):
            for vat in ("11111111", "22222222"):
                # A fresh session each time, as a script dropping its cookies would.
                self.opener.cookies.clear()
                csrf = self._csrf()
                self._post("/church/registro/validate_access", csrf_token=csrf, access_password="secreta")
                self._submit(csrf, current_position="miembro", vat=vat)
        Member = self.env["church.member"]
        self.assertTrue(Member.search([("iem_document_number", "=", "11111111")]))
        self.assertFalse(Member.search([("iem_document_number", "=", "22222222")]))
