from odoo.tests import Form, HttpCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestChurchCalendar(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.calendar_a, cls.calendar_b, cls.calendar_hidden = cls.env["calendar.calendar"].create([
            {"name": "Calendario Prueba A", "calendar_default_privacy": "public", "iem_is_public": True},
            {"name": "Calendario Prueba B", "calendar_default_privacy": "public", "iem_is_public": True},
            {"name": "Sin publicar", "calendar_default_privacy": "public"},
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

    def test_publishing_makes_the_calendar_public(self):
        user = new_test_user(self.env, "iem_cal_publisher", groups="base.group_user,iem_church_management.group_iem_admin")
        calendar = self.env["calendar.calendar"].with_user(user).create({
            "name": "Nuevo", "calendar_default_privacy": "private",
        })
        with Form(calendar, "calendar.calendar_calendar_view_form") as form:
            form.iem_is_public = True
        self.assertEqual(calendar.calendar_default_privacy, "public")

    def test_form_for_users_with_and_without_church_access(self):
        for login, groups in (
            ("iem_cal_admin", "base.group_user,iem_church_management.group_iem_admin"),
            ("iem_cal_user", "base.group_user"),
        ):
            user = new_test_user(self.env, login, groups=groups)
            calendar = self.env["calendar.calendar"].with_user(user).create({"name": login})
            with Form(calendar, "calendar.calendar_calendar_view_form") as form:
                form.name = f"{login} 2"
                self.assertEqual("iem_is_public" in form._view["fields"], login == "iem_cal_admin")

    def test_filter_by_calendar(self):
        self._event("Evento A", self.calendar_a)
        self._event("Evento B", self.calendar_b)
        self._event("Evento sin publicar", self.calendar_hidden)
        self.assertEqual(set(self._fetch()), {"Evento A", "Evento B"})
        self.assertEqual(set(self._fetch(calendar_id=self.calendar_a.id)), {"Evento A"})
        self.assertFalse(self._fetch(calendar_id=self.calendar_hidden.id))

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

    def test_invalid_parameters(self):
        for params in ({}, {"start": "x", "end": "y"}, {"start": "2020-01-01", "end": "2030-01-01"}):
            response = self.url_open("/church/calendario/eventos", params=params)
            self.assertEqual(response.status_code, 400)

    def test_page(self):
        response = self.url_open("/church/calendario")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Calendario Prueba A", response.text)
        self.assertNotIn("Sin publicar", response.text)
