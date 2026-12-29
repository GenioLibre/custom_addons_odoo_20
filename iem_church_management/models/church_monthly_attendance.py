import io
import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import xlsxwriter
from dateutil.relativedelta import relativedelta
from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.fields import Domain

_logger = logging.getLogger(__name__)
_REPORT_TIMEZONE = ZoneInfo("America/Lima")
# Leaders get until the 3rd to report the last week; later days retry whatever could not be sent.
_EMAIL_FIRST_DAY = 3
_EMAIL_LAST_DAY = 10
_MONTHS = (
    "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
    "Julio", "Agosto", "Setiembre", "Octubre", "Noviembre", "Diciembre",
)


# Emails cannot load church_monthly_report.scss: same look, as inline styles.
_CELL = "padding:7px 8px;border-bottom:1px solid #e1e5ea;vertical-align:top;font-size:13px;"
_HEAD = "padding:9px 8px;vertical-align:middle;font-size:12px;color:#ffffff;background:#1f3a5f;"
_TOTAL = "padding:7px 8px;border-top:2px solid #c9d0d8;vertical-align:top;font-size:13px;font-weight:bold;background:#e4e9f0;"
_TAG = "display:inline-block;margin:0 4px 4px 0;padding:1px 8px;border-radius:10px;font-size:12px;white-space:nowrap;"
_STATUS = "margin:14px 0;padding:10px 14px;border-radius:4px;font-size:14px;"
_EMAIL_STYLES = {
    "root": "font-family:Arial,Helvetica,sans-serif;color:#24303c;",
    "title": "font-size:22px;font-weight:bold;",
    "head_sub": "font-size:13px;color:#66727f;",
    "status_ok": _STATUS + "border-left:4px solid #2e7d5b;background:#e6f0eb;",
    "status_warn": _STATUS + "border-left:4px solid #d98a00;background:#fbf1e0;",
    "kpis": "max-width:760px;",
    "kpi": "display:inline-block;width:132px;margin:0 8px 8px 0;padding:10px 12px;border:1px solid #d9dee4;"
           "border-radius:8px;vertical-align:top;",
    "kpi_label": "font-size:12px;color:#66727f;",
    "kpi_value": "font-size:22px;font-weight:bold;",
    "section": "margin:24px 0 8px;font-size:17px;font-weight:bold;",
    "scroll": "overflow-x:auto;",
    "table": "width:100%;border-collapse:collapse;",
    "th": _HEAD + "text-align:center;",
    "odd": "background:#f3f6fa;",
    "td": _CELL + "text-align:center;",
    "td_left": _CELL + "text-align:left;",
    "group": _CELL + "text-align:left;font-weight:bold;color:#1f3a5f;background:#dbe5f1;",
    "total": _TOTAL + "text-align:center;",
    "total_left": _TOTAL + "text-align:left;",
    "muted": "font-size:12px;font-weight:normal;color:#66727f;",
    "bar": "width:110px;height:6px;margin-top:5px;background:#d9dee4;",
    "bar_ok": "height:6px;background:#2e7d5b;",
    "bar_warn": "height:6px;background:#d98a00;",
    "tag_warn": _TAG + "background:#f8e3bd;",
    "tag_care": _TAG + "background:#f4dcdc;",
    "tag_info": _TAG + "background:#eceff2;",
    "note": "margin-top:18px;font-size:12px;color:#66727f;",
}


class ChurchMonthlyAttendance(models.Model):
    _inherit = "iem.church.weekly.attendance"

    @api.model
    def _report_today(self):
        return datetime.now(_REPORT_TIMEZONE).date()

    @api.model
    def _monthly_cells(self, scope_domain, month):
        """Active cells, plus any other cell with attendance in the month.

        The second group keeps the totals equal to the weekly attendance view.
        """
        Cell = self.env["iem.church.celula"]
        active_cells = Cell.search(scope_domain + [
            ("discipulado_id.active", "=", True), ("discipulado_id.red_id.active", "=", True),
        ])
        weeks = self.search([
            ("week_end", ">=", month), ("week_end", "<", month + relativedelta(months=1)),
        ])
        reported_cells = Cell.with_context(active_test=False).search(
            scope_domain + [("id", "in", weeks.celula_id.ids)]
        )
        return (active_cells | reported_cells).sorted(
            lambda cell: (
                cell.discipulado_id.red_id.name or "", cell.discipulado_id.red_id.id,
                cell.discipulado_id.name or "", cell.discipulado_id.id, cell.name or "",
            )
        )

    @api.model
    def _monthly_rows(self, cells, month, today):
        next_month = month + relativedelta(months=1)
        # Totals include the week in progress; pending reports and alerts only look at closed weeks.
        cutoff = min(today, next_month)
        rolling_start = cutoff - timedelta(days=30)

        weeks_by_cell = defaultdict(dict)
        for week in self.search([
            ("celula_id", "in", cells.ids), ("week_end", ">=", min(month, rolling_start)),
            ("week_end", "<", next_month),
        ]):
            weeks_by_cell[week.celula_id.id][week.week_year, week.week_number] = week

        contact_counts = defaultdict(int)
        consolidation_counts = defaultdict(int)
        # Follow-ups only have a current state, which says nothing about older months.
        if month >= today.replace(day=1) - relativedelta(months=1):
            followups = self.env["iem.church.cell.followup"].search([
                ("celula_id", "in", cells.ids), ("state", "in", ["pending", "contacted"]),
            ])
            for case in followups:
                if case.kind == "absence" and case.state == "pending":
                    contact_counts[case.celula_id.id] += 1
                elif case.kind == "guest":
                    deadline = case.next_contact or case.guest_since + timedelta(days=7)
                    if deadline <= today:
                        consolidation_counts[case.celula_id.id] += 1

        tithers = self._monthly_tithers(cells, month)
        rows = []
        for cell in cells:
            cell_weeks = weeks_by_cell[cell.id]
            month_weeks = [week for week in cell_weeks.values() if week.week_end >= month]
            held = [week for week in month_weeks if week.meeting_state == "held"]
            # Unconfirmed weeks count as a meeting only when somebody attended.
            counted = held + [
                week for week in month_weeks
                if week.meeting_state in ("legacy", "draft") and week.total_attended_celula
            ]
            with_guests = [week for week in counted if week.guest_count_known]
            row = {
                "cell": cell,
                "held": len(held),
                "historical": sum(week.meeting_state == "legacy" for week in month_weeks),
                "cancelled": sum(week.meeting_state == "cancelled" for week in month_weeks),
                "pending": 0,
                "expected": 0,
                "attendance": sum(week.total_attended_celula for week in month_weeks),
                "culto": sum(week.total_attended_culto for week in month_weeks),
                "discipulado": sum(week.total_attended_discipulado for week in month_weeks),
                "tithed": len(tithers[cell.id]),
                "counted": len(counted),
                "members": {line.member_id.id for week in counted for line in week.line_ids if line.attended_celula},
                "guests": sum(week.guest_count for week in with_guests),
                "guest_weeks": len(with_guests),
                "tags": [],
            }
            rows.append(row)
            if not (cell.active and cell.discipulado_id.active and cell.discipulado_id.red_id.active):
                continue

            started = cell.create_date.date() if cell.create_date else month
            if cell_weeks:
                started = min(started, min(week.week_start for week in cell_weeks.values()))
            closed = [
                cell_weeks.get(week_end.isocalendar()[:2])
                for week_end in self._week_ends(max(started, month), cutoff)
            ]
            row["expected"] = len(closed)
            row["pending"] = sum(not week or week.meeting_state == "draft" for week in closed)
            rolling = [
                cell_weeks.get(week_end.isocalendar()[:2])
                for week_end in self._week_ends(max(started, rolling_start), cutoff)
            ]
            no_guests = (
                started <= rolling_start
                and any(week and week.meeting_state == "held" for week in rolling)
                and all(week and (
                    week.meeting_state == "cancelled"
                    or (week.meeting_state == "held" and week.guest_count_known and not week.guest_count)
                ) for week in rolling)
            )
            tags = []
            if row["pending"]:
                tags.append(("warn", _("Reporte pendiente")))
            if no_guests:
                tags.append(("info", _("Sin invitados en 30 días")))
            if contact_counts[cell.id]:
                tags.append(("care", _("%s por contactar") % contact_counts[cell.id]))
            if consolidation_counts[cell.id]:
                tags.append(("care", _("Consolidación pendiente (%s)") % consolidation_counts[cell.id]))
            row["tags"] = tags
        return rows

    @api.model
    def _monthly_tithers(self, cells, month):
        """Members of each cell with at least one tithe for the month in the financial module."""
        # sudo: not every reader of the report may open contributions; only the head count leaves here.
        contributions = self.env["iem.financial.contribution"].sudo().search([
            ("contribution_type_id.is_tithe", "=", True),
            ("state", "!=", "cancelled"), ("amount", ">", 0),
            ("contribution_year", "=", month.year), ("contribution_month", "=", str(month.month)),
            ("member_id.celula_id", "in", cells.ids),
        ])
        tithers = defaultdict(set)
        for member in contributions.member_id:
            tithers[member.celula_id.id].add(member.id)
        return tithers

    @api.model
    def _week_ends(self, start, stop):
        """Sundays from ``start`` up to, but not including, ``stop``."""
        week_end = start + timedelta(days=(6 - start.weekday()) % 7)
        while week_end < stop:
            yield week_end
            week_end += timedelta(days=7)

    @api.model
    def _monthly_weeks_label(self, month):
        week_ends = list(self._week_ends(month, month + relativedelta(months=1)))
        first_day = week_ends[0] - timedelta(days=6)
        return _("Semanas %(first)02d a %(last)02d: del %(start)s al %(end)s") % {
            "first": week_ends[0].isocalendar().week,
            "last": week_ends[-1].isocalendar().week,
            "start": first_day.strftime("%d/%m/%Y"),
            "end": week_ends[-1].strftime("%d/%m/%Y"),
        }

    @api.model
    def _monthly_columns(self):
        return (
            (_("Red"), None),
            (_("Discipulado"), None),
            (_("Célula"), None),
            (_("Realizadas"), _("Reuniones del mes confirmadas como realizadas.")),
            (_("Históricas"), _("Registros anteriores sin confirmación de si la reunión se realizó.")),
            (_("Canceladas"), _("Reuniones del mes marcadas como canceladas.")),
            (_("Pendientes"), _("Semanas cerradas que aún requieren registrar o confirmar la reunión.")),
            (_("Asistencia a célula"), _("Suma de asistencias registradas. Una persona puede contar más de una vez si asistió a varias reuniones.")),
            (_("Asistencia al culto"), _("Suma de asistencias al culto registradas en el mes.")),
            (_("Asistencia al discipulado"), _("Suma de asistencias al discipulado registradas en el mes.")),
            (_("Diezmistas"), _("Miembros con al menos un diezmo del mes en Finanzas, sin contar los anulados. Cada persona cuenta una sola vez, en su célula actual.")),
            (_("Promedio de miembros"), _("Asistencia a célula dividida entre las reuniones contabilizadas.")),
            (_("Miembros distintos"), _("Miembros que asistieron al menos una vez. Cada persona cuenta una sola vez.")),
            (_("Invitados"), _("Total de invitados en las reuniones que tienen conteo registrado.")),
            (_("Reuniones con conteo"), _("Cantidad de reuniones con conteo de invitados sobre el total de reuniones contabilizadas.")),
            (_("Alertas"), _("Avisos de la célula sobre reportes pendientes, falta de invitados, inasistencias o consolidación pendiente.")),
        )

    @api.model
    def _monthly_total(self, rows):
        keys = (
            "held", "historical", "cancelled", "pending", "expected", "attendance", "culto", "discipulado", "tithed",
            "counted", "guests", "guest_weeks",
        )
        total = {key: sum(row[key] for row in rows) for key in keys}
        total["members"] = set().union(*(row["members"] for row in rows))
        total["member_count"] = len(total["members"])
        total["reported"] = total["expected"] - total["pending"]
        total["percent"] = round(100 * total["reported"] / total["expected"]) if total["expected"] else 0
        total["average"] = round(total["attendance"] / total["counted"], 1) if total["counted"] else "—"
        total["guest_label"] = total["guests"] if total["guest_weeks"] else "—"
        return total

    @api.model
    def _monthly_table(self, rows):
        """Cell values in the order of ``_monthly_columns``; the last line holds the totals."""
        def values(line_rows, tags):
            total = self._monthly_total(line_rows)
            return [
                total["held"], total["historical"], total["cancelled"], total["pending"],
                total["attendance"], total["culto"], total["discipulado"], total["tithed"],
                total["average"], total["member_count"], total["guest_label"],
                _("%(known)s de %(all)s", known=total["guest_weeks"], all=total["counted"]) if total["counted"] else "—",
                tags,
            ]

        if not rows:
            return []
        return [
            [
                row["cell"].discipulado_id.red_id.display_name or "",
                row["cell"].discipulado_id.display_name or "", row["cell"].display_name or "",
                *values([row], ", ".join(label for _kind, label in row["tags"]) or "—"),
            ]
            for row in rows
        ] + [[_("TOTAL"), "", "", *values(rows, "")]]

    @api.model
    def _monthly_red_table(self, rows):
        """Header, one line per red and the total; empty unless there are several redes to compare."""
        rows_by_red = defaultdict(list)
        for row in rows:
            rows_by_red[row["cell"].discipulado_id.red_id].append(row)
        if len(rows_by_red) < 2:
            return []

        def line(name, pastor, red_rows):
            total = self._monthly_total(red_rows)
            return [
                name, pastor, len(red_rows),
                _("%(done)s de %(all)s", done=total["reported"], all=total["expected"]) if total["expected"] else "—",
                total["pending"], total["attendance"], total["culto"], total["discipulado"], total["tithed"],
                total["average"], total["member_count"], total["guest_label"],
            ]

        return [[
            _("Red"), _("Pastor(a) / Obrero(a)"), _("Células"), _("Reportes al día"), _("Pendientes"),
            _("Asistencia a célula"), _("Asistencia al culto"), _("Asistencia al discipulado"), _("Diezmistas"),
            _("Promedio de miembros"), _("Miembros distintos"), _("Invitados"),
        ]] + [
            line(red.display_name or "", red.pastor_id.name or _("Sin asignar"), red_rows)
            for red, red_rows in rows_by_red.items()
        ] + [line(_("TOTAL"), "", rows)]

    @api.model
    def _monthly_status(self, rows):
        """Whether the figures can be trusted yet, as (complete, message)."""
        total = self._monthly_total(rows)
        messages = []
        if total["pending"]:
            messages.append(_(
                "Datos incompletos: faltan %(pending)s de %(expected)s reportes semanales, en %(cells)s células. "
                "Los totales pueden cambiar cuando se registren.",
                pending=total["pending"], expected=total["expected"], cells=sum(bool(row["pending"]) for row in rows),
            ))
        elif total["expected"]:
            messages.append(_("Todas las semanas cerradas tienen su reporte registrado."))
        else:
            messages.append(_("No hay semanas cerradas por reportar en esta selección."))
        if total["historical"]:
            messages.append(_("%s registros históricos no confirman si la reunión se realizó.", total["historical"]))
        return not total["pending"] and not total["historical"], " ".join(messages)

    @api.model
    def _monthly_line(self, name, rows, *, is_total=False):
        """One cell, or the total of a red, as the report template shows it."""
        total = self._monthly_total(rows)
        others = []
        if total["cancelled"]:
            others.append(_("1 cancelada") if total["cancelled"] == 1 else _("%s canceladas", total["cancelled"]))
        if total["historical"]:
            others.append(_("%s sin confirmar", total["historical"]))
        return {
            **total,
            "name": name,
            "is_total": is_total,
            "other_meetings": " · ".join(others),
            "guest_partial": _("conteo en %(known)s de %(all)s", known=total["guest_weeks"], all=total["counted"])
            if total["guest_weeks"] < total["counted"] else "",
            "tags": [] if is_total else rows[0]["tags"],
        }

    @api.model
    def _monthly_report_values(self, rows, month):
        total = self._monthly_total(rows)
        complete, status = self._monthly_status(rows)
        help_by_label = dict(self._monthly_columns())
        rows_by_red = defaultdict(lambda: defaultdict(list))
        for row in rows:
            group = row["cell"].discipulado_id
            rows_by_red[group.red_id][group].append(row)

        redes = []
        for red, groups in rows_by_red.items():
            red_rows = [row for group_rows in groups.values() for row in group_rows]
            redes.append({
                "name": red.display_name or "",
                "pastor": red.pastor_id.name or _("Sin pastor asignado"),
                "cells": len(red_rows),
                "total": self._monthly_total(red_rows),
                "total_line": self._monthly_line(_("Total de la red"), red_rows, is_total=True),
                "groups": [{
                    "name": group.display_name or "",
                    "lines": [self._monthly_line(row["cell"].display_name or "", [row]) for row in group_rows],
                } for group, group_rows in groups.items()],
            })

        def column(label, source):
            return label, help_by_label.get(source)

        reported = _("%(done)s de %(all)s", done=total["reported"], all=total["expected"]) if total["expected"] else "—"
        return {
            "month_label": "%s %s" % (_MONTHS[month.month - 1], month.year),
            "weeks_label": self._monthly_weeks_label(month),
            "complete": complete,
            "status": status,
            "redes": redes,
            "kpis": [
                {"label": label, "value": value, "help": help_by_label.get(source)} for label, value, source in (
                    (_("Reportes al día"), reported, _("Pendientes")),
                    (_("Asistencia a célula"), total["attendance"], _("Asistencia a célula")),
                    (_("Promedio por reunión"), total["average"], _("Promedio de miembros")),
                    (_("Miembros distintos"), total["member_count"], _("Miembros distintos")),
                    (_("Asistencia al culto"), total["culto"], _("Asistencia al culto")),
                    (_("Asistencia al discipulado"), total["discipulado"], _("Asistencia al discipulado")),
                    (_("Diezmistas"), total["tithed"], _("Diezmistas")),
                    (_("Invitados"), total["guest_label"], _("Invitados")),
                )
            ],
            "columns": [
                column(_("Célula"), _("Célula")),
                column(_("Realizadas"), _("Realizadas")),
                column(_("Pendientes"), _("Pendientes")),
                column(_("Asistencia a célula"), _("Asistencia a célula")),
                column(_("Promedio"), _("Promedio de miembros")),
                column(_("Miembros distintos"), _("Miembros distintos")),
                column(_("Culto"), _("Asistencia al culto")),
                column(_("Discipulado"), _("Asistencia al discipulado")),
                column(_("Diezmistas"), _("Diezmistas")),
                column(_("Invitados"), _("Invitados")),
                column(_("Alertas"), _("Alertas")),
            ],
            "note": _(
                "Las semanas se cuentan completas en el mes en el que terminan, igual que en Asistencia semanal. "
                "El promedio incluye las semanas sin confirmar que tienen asistencia marcada. "
                "Los seguimientos reflejan los casos abiertos al consultar el reporte y solo se muestran en el mes actual y el anterior."
            ),
        }

    @api.model
    def _monthly_report_html(self, rows, month, *, styles=None, detail=True):
        if not rows:
            return Markup("<p>%s</p>") % _("No hay células en esta selección.")
        return self.env["ir.qweb"]._render("iem_church_management.monthly_report", {
            **self._monthly_report_values(rows, month),
            "s": styles or {},
            "detail": detail,
        })

    @api.model
    def _monthly_report_xlsx(self, rows, month, title):
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {"in_memory": True})
        line = {"border": 1, "border_color": "#D5DAE0", "valign": "vcenter"}
        formats = {
            "title": workbook.add_format({"bold": True, "font_size": 16, "font_color": "#1F3A5F"}),
            "muted": workbook.add_format({"font_color": "#66727F"}),
            "status": workbook.add_format({"bold": True, "font_color": "#9A6200"}),
            "header": workbook.add_format({
                **line, "bold": True, "font_color": "#FFFFFF", "bg_color": "#1F3A5F", "align": "center", "text_wrap": True,
            }),
            "text": workbook.add_format({**line, "text_wrap": True}),
            "number": workbook.add_format({**line, "align": "center"}),
            "warn": workbook.add_format({**line, "align": "center", "bold": True, "bg_color": "#F8E3BD"}),
            "text_odd": workbook.add_format({**line, "text_wrap": True, "bg_color": "#F3F6FA"}),
            "number_odd": workbook.add_format({**line, "align": "center", "bg_color": "#F3F6FA"}),
            "total_text": workbook.add_format({**line, "bold": True, "bg_color": "#E4E9F0"}),
            "total_number": workbook.add_format({**line, "bold": True, "bg_color": "#E4E9F0", "align": "center"}),
        }

        def write_sheet(name, labels, lines, text_columns, pending_column):
            worksheet = workbook.add_worksheet(name)
            worksheet.hide_gridlines(2)
            worksheet.set_landscape()
            worksheet.set_paper(9)
            worksheet.fit_to_pages(1, 0)
            worksheet.repeat_rows(4)
            worksheet.write_string(0, 0, title, formats["title"])
            worksheet.write_string(1, 0, self._monthly_weeks_label(month), formats["muted"])
            worksheet.write_string(2, 0, self._monthly_status(rows)[1], formats["status"])
            worksheet.set_row(4, 32)
            for col, label in enumerate(labels):
                worksheet.write_string(4, col, label, formats["header"])
            for index, values in enumerate(lines):
                is_total = index == len(lines) - 1
                for col, value in enumerate(values):
                    kind = "text" if col in text_columns else "number"
                    if is_total:
                        kind = "total_" + kind
                    elif col == pending_column and value:
                        kind = "warn"
                    elif index % 2 == 0:
                        kind += "_odd"
                    # write_string keeps names that start with "=" from becoming formulas.
                    write = worksheet.write_string if isinstance(value, str) else worksheet.write_number
                    write(5 + index, col, value, formats[kind])
            worksheet.set_column(0, len(labels) - 1, 13)
            return worksheet

        summary = self._monthly_red_table(rows)
        if summary:
            worksheet = write_sheet("Resumen por red", summary[0], summary[1:], {0, 1}, 4)
            worksheet.set_column(0, 1, 28)
            worksheet.freeze_panes(5, 1)

        labels = [label for label, _help in self._monthly_columns()]
        table = self._monthly_table(rows)
        last = len(labels) - 1
        worksheet = write_sheet("Detalle por célula", labels, table, {0, 1, 2, last}, 6)
        worksheet.set_column(0, 2, 26)
        worksheet.set_column(last, last, 48)
        worksheet.freeze_panes(5, 3)
        if len(table) > 1:
            worksheet.autofilter(4, 0, 3 + len(table), last)
        workbook.close()
        return output.getvalue()

    @api.model
    def _schedule_monthly_attendance_cron(self):
        now = datetime.now(_REPORT_TIMEZONE)
        next_call = now.replace(hour=8, minute=0, second=0, microsecond=0)
        if next_call < now:
            next_call += timedelta(days=1)
        cron = self.env.ref("iem_church_management.cron_church_email_monthly_attendance")
        cron.nextcall = next_call.astimezone(timezone.utc).replace(tzinfo=None)

    @api.model
    def _cron_email_monthly_attendance(self):
        if _EMAIL_FIRST_DAY <= self._report_today().day <= _EMAIL_LAST_DAY:
            self._send_monthly_attendance()

    @api.model
    def _monthly_recipients(self, redes):
        """Who gets the report, as ({partner: (redes, title)}, redes without anybody in charge).

        The pastor or obrero of each red, and the pastores de gobierno with every red of their predio.
        Each person gets a single email with all their redes.
        """
        predios_by_partner = defaultdict(self.env["iem.church.predio"].browse)
        for predio in redes.predio_id:
            predios_by_partner[predio.pastor_id] |= predio
        for member in self.env["church.member"].search([
            ("current_position", "=", "pastor_gobierno"), ("member_status", "=", "active"),
            ("predio_id", "in", redes.predio_id.ids),
        ]):
            predios_by_partner[member.partner_id] |= member.predio_id

        recipients = {}
        for partner in self.env["res.partner"].union([*redes.pastor_id, *predios_by_partner]):
            if not partner.active:
                continue
            predios = predios_by_partner[partner]
            own_redes = redes.filtered(lambda red: red.predio_id in predios or red.pastor_id == partner)
            others = own_redes.filtered(lambda red: red.predio_id not in predios)
            title = ", ".join(scope.display_name for scopes in (predios, others) for scope in scopes)
            recipients[partner] = (own_redes, title)
        return recipients, redes.filtered(lambda red: not red.pastor_id.active)

    @api.model
    def _monthly_report_pdf(self, rows, month, title):
        Report = self.env["ir.actions.report"]
        html = self.env["ir.qweb"]._render("iem_church_management.monthly_report_pdf", {
            "title": title,
            "report": self._monthly_report_html(rows, month, styles={**_EMAIL_STYLES, "scroll": ""}),
        })
        return Report._run_pdf_engine_without_processing(
            Report._get_pdf_engine(), ["<!DOCTYPE html>%s" % html], landscape=True,
            specific_paperformat_args={
                "data-report-margin-top": 10, "data-report-margin-bottom": 10, "data-report-header-spacing": 0,
            },
        )

    @api.model
    def _send_monthly_attendance(self, *, author=None, manual=False):
        """Queue last month's report; return how many emails and what kept others from being sent.

        A manual run always sends, and leaves the automatic one of the month untouched.
        """
        today = self._report_today()
        month = today.replace(day=1) - relativedelta(months=1)
        author = author or self.env.ref("base.user_admin").partner_id
        rows_by_red = defaultdict(list)
        for row in self._monthly_rows(self._monthly_cells([], month), month, today):
            rows_by_red[row["cell"].discipulado_id.red_id].append(row)
        redes = self.env["iem.church.red"].union(rows_by_red).filtered("active")
        recipients, unassigned = self._monthly_recipients(redes)

        problems = []
        if unassigned:
            problems.append(_("Redes sin pastor: %s.", ", ".join(unassigned.mapped("display_name"))))
        without_email = [partner.display_name for partner in recipients if not partner.email_normalized]
        if without_email:
            problems.append(_("Sin correo: %s.", ", ".join(without_email)))
        if problems:
            _logger.warning("Reporte mensual IEM: %s", " ".join(problems))

        dispatches = self.env["iem.church.monthly.dispatch"]
        pending = []
        for partner in recipients:
            if not partner.email_normalized:
                continue
            if not manual:
                existing = dispatches.search([("dispatch_key", "=", self._monthly_dispatch_key(month, partner))], limit=1)
                if existing:
                    if existing.mail_id.state == "exception":
                        existing.mail_id.mark_outgoing()
                    continue
            pending.append(partner)

        in_cron = not manual and self.env.context.get("ir_cron_progress_id")
        if in_cron:
            self.env["ir.cron"]._commit_progress(remaining=len(pending))
        sent, failed = 0, []
        for partner in pending:
            own_redes, title = recipients[partner]
            try:
                with self.env.cr.savepoint():
                    rows = [row for red, red_rows in rows_by_red.items() if red in own_redes for row in red_rows]
                    # Reserve the key first: the unique constraint prevents sending twice.
                    dispatch = dispatches if manual else dispatches.create(
                        {"dispatch_key": self._monthly_dispatch_key(month, partner)}
                    )
                    dispatch.mail_id = self._create_monthly_mail(partner, rows, month, title, author)
                sent += 1
            except Exception:
                _logger.exception("No se pudo poner en cola el reporte mensual IEM de %s (%s).", title, month)
                failed.append(partner.display_name)
            # Each email is safe on its own: when time runs out, the next run goes on with the rest.
            if in_cron and not self.env["ir.cron"]._commit_progress(1):
                break
        if failed:
            problems.append(_("No se pudo preparar el de: %s.", ", ".join(failed)))
        return sent, problems

    @api.model
    def _create_monthly_mail(self, partner, rows, month, title, author):
        link = "%s/odoo/action-%s" % (
            self.env["ir.config_parameter"].get_str("web.base.url", "").rstrip("/"),
            self.env.ref("iem_church_management.action_church_monthly_attendance").id,
        )
        return self.env["mail.mail"].create({
            "subject": _("Asistencia mensual | %(scope)s | %(month)s", scope=title, month=month.strftime("%m/%Y")),
            "body_html": Markup('<p>%s</p>%s<p>%s</p><p><a href="%s">%s</a></p>') % (
                title, self._monthly_report_html(rows, month, styles=_EMAIL_STYLES, detail=False),
                _("El detalle de cada célula está en el PDF adjunto."), link, _("Abrir reportes"),
            ),
            "attachment_ids": [fields.Command.create({
                "name": "Reporte de células %s.pdf" % month.strftime("%m-%Y"),
                "raw": self._monthly_report_pdf(rows, month, title),
                "mimetype": "application/pdf",
            })],
            "recipient_ids": [fields.Command.link(partner.id)],
            "email_from": self.env.company.email_formatted or False,
            "author_id": author.id,
            "auto_delete": False,
        })

    @api.model
    def _monthly_dispatch_key(self, month, scope):
        return "%s:%s:%s" % (month, scope._name, scope.id)


class ChurchMonthlyDispatch(models.Model):
    _name = "iem.church.monthly.dispatch"
    _description = "Envío de reporte mensual de asistencia"

    dispatch_key = fields.Char(required=True)
    mail_id = fields.Many2one("mail.mail", ondelete="set null")

    _unique_dispatch = models.Constraint("UNIQUE(dispatch_key)", "El reporte de este período ya está en cola.")


class ChurchMonthlyAttendanceReport(models.TransientModel):
    _name = "iem.church.monthly.attendance.report"
    _description = "Reporte mensual de células"

    @api.model
    def _selection_period(self):
        month = self.env["iem.church.weekly.attendance"]._report_today().replace(day=1)
        months = [month - relativedelta(months=offset) for offset in range(36)]
        return [(value.strftime("%Y-%m"), "%s %s" % (_MONTHS[value.month - 1], value.year)) for value in months]

    period = fields.Selection(
        selection="_selection_period", string="Mes", required=True,
        default=lambda self: self.env["iem.church.weekly.attendance"]._report_today().strftime("%Y-%m"),
    )
    red_id = fields.Many2one("iem.church.red", string="Red")
    discipulado_id = fields.Many2one("iem.church.discipulado", string="Discipulado")
    available_red_ids = fields.Many2many("iem.church.red", compute="_compute_available_scope")
    report_html = fields.Html(compute="_compute_report_html")

    @api.depends_context("uid")
    @api.depends("period")
    def _compute_available_scope(self):
        self.available_red_ids = self._user_redes()

    @api.onchange("red_id")
    def _onchange_red_id(self):
        if self.red_id and self.discipulado_id.red_id != self.red_id:
            self.discipulado_id = False

    def _compute_display_name(self):
        for wizard in self:
            wizard.display_name = _("Reporte mensual de células")

    @api.model
    def _user_redes(self):
        """Redes the user may see: their own scope plus every red they are the pastor of."""
        Red = self.env["iem.church.red"].with_context(active_test=False)
        user = self.env.user
        if self.env.su or user.has_group("base.group_system") or user.has_group("iem_church_management.group_iem_admin"):
            return Red.search([])
        partner = user.partner_id
        own_predio = Domain("predio_id", "=", partner.predio_id.id)
        own_red = own_predio & Domain("id", "=", partner.red_id.id)
        in_charge = Domain("pastor_id", "=", partner.id)
        # Keep in step with the ir.access records of the attendance and follow-up models.
        if user.has_group("iem_church_management.group_iem_pastor_gobierno"):
            return Red.search(own_predio | in_charge)
        if user.has_group("iem_church_management.group_iem_pastor"):
            return Red.search(own_red | in_charge)
        return Red.search(own_red)

    def _cell_domain(self):
        self.ensure_one()
        domain = [("discipulado_id.red_id", "in", self._user_redes().ids)]
        if self.red_id:
            domain.append(("discipulado_id.red_id", "=", self.red_id.id))
        if self.discipulado_id:
            domain.append(("discipulado_id", "=", self.discipulado_id.id))
        user = self.env.user
        if not self.env.su and not any(user.has_group(group) for group in (
            "base.group_system", "iem_church_management.group_iem_admin",
            "iem_church_management.group_iem_pastor_gobierno", "iem_church_management.group_iem_pastor",
        )):
            domain.append(("discipulado_id", "=", user.partner_id.discipulado_id.id))
        return domain

    def action_open_followups(self):
        self.ensure_one()
        self.check_access("read")
        cells = self.env["iem.church.celula"].search(self._cell_domain() + [
            ("discipulado_id.active", "=", True), ("discipulado_id.red_id.active", "=", True),
        ])
        action = self.env["ir.actions.actions"]._for_xml_id("iem_church_management.action_church_cell_followup")
        action["domain"] = [("celula_id", "in", cells.ids)]
        return action

    def _get_report_data(self):
        self.ensure_one()
        report = self.env["iem.church.weekly.attendance"]
        month = fields.Date.to_date("%s-01" % self.period)
        cells = report._monthly_cells(self._cell_domain(), month)
        return report._monthly_rows(cells, month, report._report_today()), month

    def action_export_xlsx(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_url",
            "url": "/iem_church_management/monthly_report/%s/xlsx" % self.id,
            "target": "download",
        }

    def _export_xlsx(self):
        rows, month = self._get_report_data()
        title = _("Reporte mensual de células - %(month)s %(year)s") % {
            "month": _MONTHS[month.month - 1], "year": month.year,
        }
        return self.env["iem.church.weekly.attendance"]._monthly_report_xlsx(rows, month, title)

    @api.depends("period", "red_id", "discipulado_id")
    def _compute_report_html(self):
        report = self.env["iem.church.weekly.attendance"]
        for wizard in self:
            if not wizard.period:
                wizard.report_html = False
                continue
            rows, month = wizard._get_report_data()
            wizard.report_html = report._monthly_report_html(rows, month)
