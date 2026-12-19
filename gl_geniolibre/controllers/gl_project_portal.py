from odoo import http
from odoo.http import request
from datetime import datetime, timedelta, time as datetime_time
from werkzeug.exceptions import Forbidden
import logging

_logger = logging.getLogger(__name__)


class PortalProjectCalendar(http.Controller):
    def _get_accessible_project(self, project_id):
        """Proyecto visible para el usuario según las reglas de acceso de Odoo
        (en el portal: proyectos compartidos en los que es colaborador)."""
        return request.env['project.project'].search([('id', '=', project_id)], limit=1)

    @http.route('/my/projects/<int:project_id>/calendar', type='http', auth="user", website=True)
    def portal_project_calendar(self, project_id, **kw):
        project = self._get_accessible_project(project_id)

        if not project:
            return request.redirect('/my')

        return request.render('gl_geniolibre.portal_project_calendar_page', {
            'project': project,
        })

    @http.route('/my/projects/<int:project_id>/calendar/events', type='jsonrpc', auth="user", methods=[
        'POST'
    ], website=True)
    def portal_project_calendar_events(self, project_id, start=None, end=None, **kw):

        # Verificar proyecto con la misma regla de acceso del endpoint HTML
        project = self._get_accessible_project(project_id)
        if not project:
            raise Forbidden("No tiene permisos para acceder a este proyecto.")

        # Construir dominio de búsqueda
        domain = [
            ('project_id', '=', project_id)
        ]

        # Filtrar por fechas si se proporcionan
        if start:
            try:
                start_date = datetime.fromisoformat(start.replace('Z', '+00:00'))
                domain.append((
                    'fecha_publicacion',
                    '>=',
                    datetime.combine(start_date.date(), datetime_time.min),
                ))
            except ValueError as e:
                _logger.warning("Fecha start inválida en calendario portal (project_id=%s): %s", project_id, e)

        if end:
            try:
                end_date = datetime.fromisoformat(end.replace('Z', '+00:00'))
                domain.append((
                    'fecha_publicacion',
                    '<',
                    datetime.combine(end_date.date() + timedelta(days=1), datetime_time.min),
                ))
            except ValueError as e:
                _logger.warning("Fecha end inválida en calendario portal (project_id=%s): %s", project_id, e)

        # Buscar tareas
        tasks = request.env['project.task'].search(domain)

        events = []
        for task in tasks:
            if task.fecha_publicacion:
                event_data = {
                    "id": task.id,
                    "title": task.name,
                    "start": task.fecha_publicacion.isoformat(),  # ISO para FullCalendar
                    "allDay": False,  # mostrar fecha y hora
                    "url": f"/my/projects/{project_id}/task/{task.id}",
                    "color": self._get_status_color(task.post_estado),
                    "extendedProps": {
                        "estado": task.post_estado or "sin estado",
                        "fecha_publicacion": task.fecha_publicacion.strftime("%d/%m/%Y %H:%M"),
                        # 👈 formato dd/MM/yyyy HH:mm
                    }
                }
                events.append(event_data)

        return events

    # Colores por estado de publicación (se repiten en la leyenda del portal).
    STATUS_COLORS = {
        'pendiente': '#6c757d',
        'programado': '#17a2b8',
        'procesando': '#ffc107',
        'revisando': '#ffc107',
        'publicado': '#28a745',
        'cancelado': '#343a40',
        'error': '#dc3545',
    }

    def _get_status_color(self, status):
        return self.STATUS_COLORS.get((status or '').strip().lower(), '#007bff')
