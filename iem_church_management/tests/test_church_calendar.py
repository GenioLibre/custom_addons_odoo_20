from psycopg2 import IntegrityError

from odoo.tests import Form, HttpCase, new_test_user, tagged
from odoo.tools import mute_logger


@tagged("post_install", "-at_install")
class TestChurchCalendar(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        predio = cls.env["iem.church.predio"].create({"name": "Predio prueba"})
        cls.red_a, cls.red_b = cls.env["iem.church.red"].create([
            {"name": "Red Prueba A", "predio_id": predio.id},
            {"name": "Red Prueba B", "predio_id": predio.id},
        ])
        cls.calendar_a, cls.calendar_b, cls.calendar_unlinked = cls.env["calendar.calendar"].create([
            {"name": "A", "calendar_default_privacy": "public", "iem_red_id": cls.red_a.id},
            {"name": "B", "calendar_default_privacy": "public", "iem_red_id": cls.red_b.id},
            {"name": "Sin red", "calendar_default_privacy": "public"},
        ])

    def _event(self, name, calendar, **vals):
        return self.env["calendar.event"].create({
            "name": name,
            "calendar_id": calendar.id,
            "start": "2027-03-10 00:30:00",
            "stop": "2027-03-10 02:00:00",
            **vals,
        })

    def _fetch(self, **params):
        params = {"start": "2027-03-01T00:00:00", "end": "2027-04-05T00:00:00", **params}
        response = self.url_open("/church/calendario/eventos", params=params)
        self.assertEqual(response.status_code, 200)
        return {event["title"]: event for event in response.json()}

    def test_one_calendar_per_red(self):
        with mute_logger("odoo.sql_db"), self.assertRaises(IntegrityError), self.cr.savepoint():
            self.calendar_unlinked.iem_red_id = self.red_a

    def test_form_for_users_with_and_without_church_access(self):
        for login, groups in (
            ("iem_cal_admin", "base.group_user,iem_church_management.group_iem_admin"),
            ("iem_cal_user", "base.group_user"),
        ):
            user = new_test_user(self.env, login, groups=groups)
            calendar = self.env["calendar.calendar"].with_user(user).create({"name": login})
            with Form(calendar, "calendar.calendar_calendar_view_form") as form:
                form.name = f"{login} 2"
                self.assertEqual("iem_red_id" in form._view["fields"], login == "iem_cal_admin")

    def test_filter_by_red(self):
        self._event("Evento A", self.calendar_a)
        self._event("Evento B", self.calendar_b)
        self._event("Evento sin red", self.calendar_unlinked)
        self.assertEqual(set(self._fetch()), {"Evento A", "Evento B"})
        self.assertEqual(set(self._fetch(red_id=self.red_a.id)), {"Evento A"})

    def test_only_public_events(self):
        self._event("Público", self.calendar_a)
        for privacy in ("private", "confidential", "members_only"):
            self._event(privacy, self.calendar_a, privacy=privacy)
        self._event("Borrador", self.calendar_a, is_draft=True)
        self.calendar_b.calendar_default_privacy = "private"
        self._event("Calendario privado", self.calendar_b)
        self._event("Excepción pública", self.calendar_b, privacy="public")
        self.assertEqual(set(self._fetch()), {"Público", "Excepción pública"})

    def test_dates(self):
        self._event("Con hora", self.calendar_a)
        self._event("Todo el día", self.calendar_a, allday=True, start_date="2027-03-12", stop_date="2027-03-13")
        events = self._fetch()
        self.assertEqual(events["Con hora"]["start"], "2027-03-09T19:30:00")
        self.assertEqual(events["Todo el día"]["start"], "2027-03-12")
        self.assertEqual(events["Todo el día"]["end"], "2027-03-14")

    def test_archived_red_is_not_published(self):
        self._event("Evento A", self.calendar_a)
        self.red_a.active = False
        self.assertFalse(self._fetch())

    def test_invalid_parameters(self):
        for params in ({}, {"start": "x", "end": "y"}, {"start": "2020-01-01", "end": "2030-01-01"}):
            response = self.url_open("/church/calendario/eventos", params=params)
            self.assertEqual(response.status_code, 400)

    def test_page(self):
        response = self.url_open("/church/calendario")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Red Prueba A", response.text)
        self.assertNotIn("Sin red", response.text)
