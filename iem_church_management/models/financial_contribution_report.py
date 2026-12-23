import io
from datetime import date

import xlsxwriter
from markupsafe import escape

from odoo import _, api, fields, models
from odoo.fields import Domain


class IemFinancialContributionReportMixin(models.AbstractModel):
    _name = "iem.financial.contribution.report.mixin"
    _description = "IEM Financial Contribution Report Mixin"

    @api.model
    def _month_headers(self):
        return [
            (1, self.env._("Enero")),
            (2, self.env._("Febrero")),
            (3, self.env._("Marzo")),
            (4, self.env._("Abril")),
            (5, self.env._("Mayo")),
            (6, self.env._("Junio")),
            (7, self.env._("Julio")),
            (8, self.env._("Agosto")),
            (9, self.env._("Septiembre")),
            (10, self.env._("Octubre")),
            (11, self.env._("Noviembre")),
            (12, self.env._("Diciembre")),
        ]

    @api.model
    def _default_report_year(self):
        return fields.Date.context_today(self).year

    @api.model
    def _report_domain(self, year, contribution_type_ids=None):
        in_year = Domain("contribution_year", "=", year)
        if 1 <= year <= 9999:
            # Without a contribution year, the registration date decides: no confirmed money is left out.
            in_year |= (
                Domain("contribution_year", "=", False)
                & Domain("registration_date", ">=", date(year, 1, 1))
                & Domain("registration_date", "<=", date(year, 12, 31))
            )
        domain = Domain("state", "=", "confirmed") & in_year
        if contribution_type_ids:
            domain &= Domain("contribution_type_id", "in", contribution_type_ids)
        return domain

    @api.model
    def _get_report_payload(self, year, contribution_type_ids=None):
        """Contributions per member and month, one section per currency.

        Soles and dollars are separate funds: they are never converted or added together.
        """
        records = self.env["iem.financial.contribution"].search_read(
            self._report_domain(year, contribution_type_ids=contribution_type_ids),
            ["predio_id", "red_id", "member_id", "contribution_month", "amount", "currency_id"],
            order="predio_id, red_id, member_id, contribution_month, id",
        )
        records_by_currency = {}
        for rec in records:
            records_by_currency.setdefault(rec["currency_id"][0], []).append(rec)

        currencies = self.env["res.currency"].browse(list(records_by_currency)).sorted(
            lambda currency: (currency != self.env.company.currency_id, currency.name)
        )
        sections = [
            dict(self._report_section(records_by_currency[currency.id]), currency=currency)
            for currency in currencies
        ]
        type_names = []
        if contribution_type_ids:
            type_names = self.env["iem.financial.contribution.type"].browse(contribution_type_ids).mapped("name")
        return {
            "year": year,
            "sections": sections,
            "member_count": len({rec["member_id"][0] for rec in records if rec.get("member_id")}),
            "type_names": type_names,
        }

    @api.model
    def _report_section(self, records):
        month_headers = self._month_headers()
        if any(not rec["contribution_month"] for rec in records):
            month_headers.append((0, _("Sin mes")))
        predio_map = {}
        total_by_month = {month: 0.0 for month, _label in month_headers}

        for rec in records:
            member_value = rec.get("member_id") or [0, _("Sin miembro")]
            predio_value = rec.get("predio_id") or [0, _("Sin predio")]
            red_value = rec.get("red_id") or [0, _("Sin red")]
            month = int(rec.get("contribution_month") or 0)

            predio_bucket = predio_map.setdefault(
                predio_value[0],
                {"name": predio_value[1], "reds": {}},
            )
            red_bucket = predio_bucket["reds"].setdefault(
                red_value[0],
                {"name": red_value[1], "members": {}},
            )
            member_bucket = red_bucket["members"].setdefault(
                member_value[0],
                {
                    "name": member_value[1],
                    "months": {month_number: 0.0 for month_number, _label in month_headers},
                },
            )

            amount = rec.get("amount") or 0.0
            member_bucket["months"][month] += amount
            total_by_month[month] += amount

        rows = []
        for predio_data in sorted(predio_map.values(), key=lambda item: (item["name"] or "").lower()):
            red_rows = []
            for red_data in sorted(predio_data["reds"].values(), key=lambda item: (item["name"] or "").lower()):
                member_rows = []
                for member_data in sorted(red_data["members"].values(), key=lambda item: (item["name"] or "").lower()):
                    months = {
                        month: round(member_data["months"].get(month, 0.0), 2)
                        for month, _label in month_headers
                    }
                    member_rows.append(
                        {
                            "name": member_data["name"],
                            "months": months,
                            "total": round(sum(months.values()), 2),
                        }
                    )
                red_rows.append({"name": red_data["name"], "members": member_rows})
            rows.append({"name": predio_data["name"], "reds": red_rows})

        return {
            "rows": rows,
            "months": month_headers,
            "total_amount": round(sum(total_by_month.values()), 2),
            "totals": {month: round(total_by_month[month], 2) for month, _label in month_headers},
        }

    @api.model
    def _currency_label(self, currency):
        return f"{currency.name} ({currency.symbol})" if currency.symbol else currency.name

    @api.model
    def _totals_text(self, payload):
        return " · ".join(
            f"{section['currency'].symbol or section['currency'].name} {self._format_amount(section['total_amount']) or '0.00'}"
            for section in payload["sections"]
        )

    @api.model
    def _format_amount(self, amount):
        return f"{amount:,.2f}" if amount else ""

    @api.model
    def _build_report_html(self, payload):
        filter_text = escape(", ".join(payload.get("type_names") or [])) or escape(_("Todos los tipos"))
        if not payload["sections"]:
            return f"""
                <div class="alert alert-info" role="alert">
                    {escape(_('No hay contribuciones confirmadas para el filtro seleccionado.'))}<br/>
                    <strong>{escape(_('Año'))}:</strong> {payload['year']}<br/>
                    <strong>{escape(_('Tipos'))}:</strong> {filter_text}
                </div>
            """

        html_parts = [
            "<div>",
            f"<p><strong>{escape(_('Año'))}:</strong> {payload['year']}<br/><strong>{escape(_('Tipos'))}:</strong> {filter_text}</p>",
        ]
        for section in payload["sections"]:
            month_headers = section["months"]
            column_count = len(month_headers) + 2
            html_parts.append(
                f"<h4>{escape(_('Moneda'))}: {escape(self._currency_label(section['currency']))}</h4>"
                f"<p><strong>{escape(_('Suma total'))}:</strong> {escape(self._format_amount(section['total_amount']))}</p>"
            )
            html_parts.append(
                """
                <div class="table-responsive">
                    <table class="table table-sm table-bordered o_list_table">
                        <thead>
                            <tr>
                                <th>Miembro</th>
                """
            )
            for _month, label in month_headers:
                html_parts.append(f"<th class='text-center'>{escape(label)}</th>")
            html_parts.append("<th class='text-end'>Total</th></tr></thead><tbody>")

            for predio_row in section["rows"]:
                html_parts.append(
                    f"<tr class='table-active'><td colspan='{column_count}'><strong>{escape(_('Predio'))}: {escape(predio_row['name'])}</strong></td></tr>"
                )
                for red_row in predio_row["reds"]:
                    html_parts.append(
                        f"<tr class='table-light'><td colspan='{column_count}'><strong>{escape(_('Red'))}: {escape(red_row['name'])}</strong></td></tr>"
                    )
                    for member_row in red_row["members"]:
                        html_parts.append(f"<tr><td>{escape(member_row['name'])}</td>")
                        for month, _label in month_headers:
                            html_parts.append(
                                f"<td class='text-end'>{escape(self._format_amount(member_row['months'].get(month, 0.0)))}</td>"
                            )
                        html_parts.append(f"<td class='text-end'><strong>{escape(self._format_amount(member_row['total']))}</strong></td></tr>")

            html_parts.append("<tr class='table-secondary'><td><strong>Total general</strong></td>")
            for month, _label in month_headers:
                html_parts.append(
                    f"<td class='text-end'><strong>{escape(self._format_amount(section['totals'].get(month, 0.0)))}</strong></td>"
                )
            html_parts.append(
                f"<td class='text-end'><strong>{escape(self._format_amount(section['total_amount']))}</strong></td></tr>"
            )
            html_parts.append("</tbody></table></div>")
        html_parts.append("</div>")
        return "".join(html_parts)

    @api.model
    def _build_export_filename(self, year, include_amounts=True):
        suffix = "montos" if include_amounts else "checks"
        return f"reporte_contribuciones_{year}_{suffix}.xlsx"

    @api.model
    def _export_payload_to_xlsx(self, payload, include_amounts=True):
        """One sheet per currency: soles and dollars are not added together."""
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {"in_memory": True})
        formats = {
            "header": workbook.add_format({"bold": True, "bg_color": "#D9E2F3", "border": 1, "align": "center"}),
            "group": workbook.add_format({"bold": True, "bg_color": "#EDEDED", "border": 1}),
            "text": workbook.add_format({"border": 1}),
            "check_total": workbook.add_format({"bold": True, "bg_color": "#FFF2CC", "border": 1}),
        }
        if not payload["sections"]:
            workbook.add_worksheet(_("Contribuciones")[:31]).write_string(
                0, 0, _("No hay contribuciones confirmadas para el filtro seleccionado.")
            )
        for section in payload["sections"]:
            currency = section["currency"]
            number_format = f'"{currency.symbol}" #,##0.00' if currency.symbol else "#,##0.00"
            formats["amount"] = workbook.add_format({"border": 1, "num_format": number_format})
            formats["total"] = workbook.add_format(
                {"bold": True, "bg_color": "#FFF2CC", "border": 1, "num_format": number_format}
            )
            worksheet = workbook.add_worksheet(currency.name[:31])
            self._write_xlsx_section(worksheet, section, formats, include_amounts)
        workbook.close()

        xlsx_data = output.getvalue()
        attachment = self.env["ir.attachment"].create(
            {
                "name": self._build_export_filename(payload["year"], include_amounts=include_amounts),
                "type": "binary",
                "raw": xlsx_data,
                "mimetype": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "res_model": self._name,
                "public": False,
            }
        )
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{attachment.id}?download=true",
            "target": "self",
        }

    @api.model
    def _write_xlsx_section(self, worksheet, section, formats, include_amounts):
        month_headers = section["months"]
        headers = [_("Miembro")] + [label for _month, label in month_headers] + [_("Total")]
        for col, title in enumerate(headers):
            worksheet.write_string(0, col, title, formats["header"])

        member_rows = []
        row_idx = 1
        for predio_row in section["rows"]:
            worksheet.merge_range(row_idx, 0, row_idx, len(headers) - 1, f"{_('Predio')}: {predio_row['name']}", formats["group"])
            row_idx += 1
            for red_row in predio_row["reds"]:
                worksheet.merge_range(row_idx, 0, row_idx, len(headers) - 1, f"{_('Red')}: {red_row['name']}", formats["group"])
                row_idx += 1
                for member_row in red_row["members"]:
                    member_rows.append(member_row)
                    worksheet.write_string(row_idx, 0, member_row["name"] or "", formats["text"])
                    for col_offset, (month, _label) in enumerate(month_headers, start=1):
                        amount = member_row["months"].get(month, 0.0)
                        if include_amounts:
                            if amount:
                                worksheet.write_number(row_idx, col_offset, amount, formats["amount"])
                            else:
                                worksheet.write_blank(row_idx, col_offset, "", formats["amount"])
                        else:
                            worksheet.write_string(row_idx, col_offset, "X" if amount else "", formats["text"])
                    if include_amounts:
                        worksheet.write_number(row_idx, len(headers) - 1, member_row["total"], formats["amount"])
                    else:
                        checks = sum(1 for month, _label in month_headers if member_row["months"].get(month))
                        worksheet.write_number(row_idx, len(headers) - 1, checks, formats["text"])
                    row_idx += 1

        total_format = formats["total"] if include_amounts else formats["check_total"]
        worksheet.write_string(row_idx, 0, _("Total general"), total_format)
        for col_offset, (month, _label) in enumerate(month_headers, start=1):
            if include_amounts:
                value = section["totals"].get(month, 0.0)
            else:
                value = sum(1 for member_row in member_rows if member_row["months"].get(month))
            worksheet.write_number(row_idx, col_offset, value, total_format)
        if include_amounts:
            total = section["total_amount"]
        else:
            total = sum(1 for member_row in member_rows for month, _label in month_headers if member_row["months"].get(month))
        worksheet.write_number(row_idx, len(headers) - 1, total, total_format)

        worksheet.set_column(0, 0, 36)
        worksheet.set_column(1, len(headers) - 1, 14)


class IemFinancialContributionReportYearWizard(models.TransientModel):
    _name = "iem.financial.contribution.report.year.wizard"
    _description = "IEM Financial Contribution Report Year Wizard"
    _inherit = "iem.financial.contribution.report.mixin"

    year = fields.Integer(string="Año", required=True, default=lambda self: self._default_report_year())
    contribution_type_ids = fields.Many2many(
        "iem.financial.contribution.type",
        "iem_financial_contribution_report_year_type_rel",
        "wizard_id",
        "type_id",
        string="Tipos de contribución",
    )

    def action_open_report(self):
        self.ensure_one()
        report = self.env["iem.financial.contribution.report.wizard"].create(
            {
                "year": self.year,
                "contribution_type_ids": [(6, 0, self.contribution_type_ids.ids)],
            }
        )
        return {
            "type": "ir.actions.act_window",
            "name": _("Reporte de contribuciones"),
            "res_model": "iem.financial.contribution.report.wizard",
            "view_mode": "form",
            "res_id": report.id,
            "view_id": self.env.ref("iem_church_management.view_iem_financial_contribution_report_wizard_form").id,
            "target": "current",
        }


class IemFinancialContributionReportWizard(models.TransientModel):
    _name = "iem.financial.contribution.report.wizard"
    _description = "IEM Financial Contribution Report Wizard"
    _inherit = "iem.financial.contribution.report.mixin"

    year = fields.Integer(string="Año", required=True, default=lambda self: self._default_report_year())
    contribution_type_ids = fields.Many2many(
        "iem.financial.contribution.type",
        "iem_financial_contribution_report_type_rel",
        "wizard_id",
        "type_id",
        string="Tipos de contribución",
    )
    report_html = fields.Html(string="Reporte", compute="_compute_report_html", sanitize=False)
    member_count = fields.Integer(string="Miembros con contribuciones", compute="_compute_report_stats")
    totals_text = fields.Char(string="Totales por moneda", compute="_compute_report_stats")

    @api.depends("year", "contribution_type_ids")
    def _compute_report_html(self):
        for rec in self:
            payload = rec._get_report_payload(rec.year, contribution_type_ids=rec.contribution_type_ids.ids)
            rec.report_html = rec._build_report_html(payload)

    @api.depends("year", "contribution_type_ids")
    def _compute_report_stats(self):
        for rec in self:
            payload = rec._get_report_payload(rec.year, contribution_type_ids=rec.contribution_type_ids.ids)
            rec.member_count = payload["member_count"]
            rec.totals_text = rec._totals_text(payload) or "—"

    def action_refresh(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Reporte de contribuciones"),
            "res_model": "iem.financial.contribution.report.wizard",
            "view_mode": "form",
            "res_id": self.id,
            "view_id": self.env.ref("iem_church_management.view_iem_financial_contribution_report_wizard_form").id,
            "target": "current",
        }

    def action_open_year_selector(self):
        self.ensure_one()
        wizard = self.env["iem.financial.contribution.report.year.wizard"].create(
            {
                "year": self.year,
                "contribution_type_ids": [(6, 0, self.contribution_type_ids.ids)],
            }
        )
        return {
            "type": "ir.actions.act_window",
            "name": _("Seleccionar año"),
            "res_model": "iem.financial.contribution.report.year.wizard",
            "view_mode": "form",
            "res_id": wizard.id,
            "view_id": self.env.ref("iem_church_management.view_iem_financial_contribution_report_year_wizard_form").id,
            "target": "new",
        }

    def action_open_export_wizard(self):
        self.ensure_one()
        wizard = self.env["iem.financial.contribution.report.export.wizard"].create(
            {
                "year": self.year,
                "contribution_type_ids": [(6, 0, self.contribution_type_ids.ids)],
            }
        )
        return {
            "type": "ir.actions.act_window",
            "name": _("Exportar reporte"),
            "res_model": "iem.financial.contribution.report.export.wizard",
            "view_mode": "form",
            "res_id": wizard.id,
            "view_id": self.env.ref("iem_church_management.view_iem_financial_contribution_report_export_wizard_form").id,
            "target": "new",
        }


class IemFinancialContributionReportExportWizard(models.TransientModel):
    _name = "iem.financial.contribution.report.export.wizard"
    _description = "IEM Financial Contribution Report Export Wizard"
    _inherit = "iem.financial.contribution.report.mixin"

    year = fields.Integer(string="Año", required=True, default=lambda self: self._default_report_year())
    contribution_type_ids = fields.Many2many(
        "iem.financial.contribution.type",
        "iem_financial_contribution_report_export_type_rel",
        "wizard_id",
        "type_id",
        string="Tipos de contribución",
    )
    include_amounts = fields.Boolean(string="Generar excel con montos", default=True)

    def action_export_xlsx(self):
        self.ensure_one()
        payload = self._get_report_payload(self.year, contribution_type_ids=self.contribution_type_ids.ids)
        return self._export_payload_to_xlsx(payload, include_amounts=self.include_amounts)
