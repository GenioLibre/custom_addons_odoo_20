import json

from odoo import http
from odoo.http import request
from odoo.http.stream import content_disposition


class IemChurchWeeklyAttendanceController(http.Controller):
    @http.route("/iem_church_management/monthly_report/<int:report_id>/xlsx", type="http", auth="user", methods=["GET"])
    def export_monthly_xlsx(self, report_id, **kwargs):
        report = request.env["iem.church.monthly.attendance.report"].browse(report_id).exists()
        if not report:
            return request.not_found()
        report.check_access("read")
        return request.make_response(
            report._export_xlsx(),
            headers=[
                ("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                ("Content-Disposition", content_disposition("reporte_mensual_celulas_%s.xlsx" % report.period)),
            ],
        )

    @http.route("/iem_church_management/weekly_attendance/export_xlsx", type="http", auth="user", methods=["POST"])
    def export_xlsx(self, domain="[]", context="{}", **kwargs):
        content = request.env["iem.church.weekly.attendance"].export_filtered_xlsx(
            domain=json.loads(domain),
            context=json.loads(context),
        )
        return request.make_response(
            content,
            headers=[
                ("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                ("Content-Disposition", content_disposition("reporte_celulas.xlsx")),
            ],
        )
