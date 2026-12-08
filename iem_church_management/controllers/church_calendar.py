from collections import Counter
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from odoo import http
from odoo.http import request

_CHURCH_TIMEZONE = ZoneInfo("America/Lima")
_MAX_RANGE = timedelta(days=62)
# Same palette as the backend calendar ($o-colors in web).
_COLORS = [
    "#a2a2a2", "#ee2d2d", "#dc8534", "#e8bb1d", "#5794dd", "#9f628f",
    "#db8865", "#41a9a2", "#304be0", "#ee2f8a", "#61c36e", "#9872e6",
]


class IemChurchCalendarController(http.Controller):
    def _get_calendars(self):
        return request.env["calendar.calendar"].sudo().search([("iem_red_id.active", "=", True)])

    def _get_color(self, calendar):
        # Colors are stored per user: publish the one chosen by the calendar owner.
        owner = calendar.calendar_user_ids.filtered(lambda user: user.access_role == "owner")[:1]
        return _COLORS[(owner.filter_color or 0) % len(_COLORS)]

    @http.route("/church/calendario", type="http", auth="public", website=True, methods=["GET"])
    def church_calendar(self, **kwargs):
        calendars = self._get_calendars()
        names = Counter(calendars.iem_red_id.mapped("name"))
        redes = []
        for calendar in calendars:
            red = calendar.iem_red_id
            name = red.name if names[red.name] == 1 else f"{red.name} ({red.predio_id.name})"
            redes.append({"id": red.id, "name": name, "color": self._get_color(calendar)})
        redes.sort(key=lambda red: red["name"].casefold())
        return request.render("iem_church_management.church_calendar_page", {"redes": redes})

    @http.route("/church/calendario/eventos", type="http", auth="public", website=True, methods=["GET"], sitemap=False)
    def church_calendar_events(self, start="", end="", red_id="", **kwargs):
        try:
            first_day = datetime.fromisoformat(start[:10]).date()
            last_day = datetime.fromisoformat(end[:10]).date()
            red_id = int(red_id or 0)
        except ValueError:
            return request.make_json_response({"error": "Parámetros no válidos."}, status=400)
        if not timedelta(0) < last_day - first_day <= _MAX_RANGE:
            return request.make_json_response({"error": "Rango de fechas no válido."}, status=400)

        calendars = self._get_calendars()
        if red_id:
            calendars = calendars.filtered(lambda calendar: calendar.iem_red_id.id == red_id)
        colors = {calendar.id: self._get_color(calendar) for calendar in calendars}

        # One extra day on each side covers the timezone offset; the browser drops the excess.
        # sudo skips Odoo's own privacy filter, so only public events may be requested here.
        events = request.env["calendar.event"].sudo().search([
            ("calendar_id", "in", calendars.ids),
            ("effective_privacy", "=", "public"),
            ("is_draft", "=", False),
            ("start", "<", datetime.combine(last_day + timedelta(days=1), time.min)),
            ("stop", ">=", datetime.combine(first_day - timedelta(days=1), time.min)),
        ], order="start, id")
        return request.make_json_response([
            self._prepare_event(event, colors[event.calendar_id.id]) for event in events
        ])

    def _prepare_event(self, event, color):
        if event.allday:
            start = event.start_date
            end = event.stop_date + timedelta(days=1)  # FullCalendar excludes the last day
        else:
            # Without offset, every visitor sees the church's local time.
            start, end = (
                value.replace(tzinfo=timezone.utc).astimezone(_CHURCH_TIMEZONE).replace(tzinfo=None)
                for value in (event.start, event.stop)
            )
        return {
            "id": event.id,
            "title": event.name,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "allDay": event.allday,
            "redColor": color,
            "red": event.calendar_id.iem_red_id.name,
            "location": event.location or "",
        }
