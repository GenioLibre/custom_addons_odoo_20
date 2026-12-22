import json
import time
from datetime import timedelta

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .gl_social_metrics import HISTORY_DAYS, NETWORKS

# Margen para que la pantalla responda antes del límite del servidor.
GENERATE_SECONDS = 60
TOTAL_LABELS = (
    ("followers", "Seguidores"), ("followers_change", "Cambio de seguidores"), ("followers_gained", "Seguidores nuevos"),
    ("views", "Visualizaciones"), ("reach_daily_average", "Alcance diario promedio"),
    ("reach_daily_max", "Alcance diario máximo"), ("interactions", "Interacciones"),
    ("profile_views", "Visitas al perfil"), ("likes", "Me gusta"), ("comments", "Comentarios"),
    ("shares", "Compartidos"), ("saves", "Guardados"), ("clicks", "Clics"),
    ("posts_views", "Visualizaciones de publicaciones"), ("posts_interactions", "Interacciones de publicaciones"),
)


class gl_social_reports(models.Model):
    _name = 'gl.social.reports'
    _rec_name = 'partner_id'
    _description = 'Resumen de métricas sociales por cliente'
    _order = 'date_end desc, id desc'

    partner_id = fields.Many2one(
        comodel_name='res.partner',
        string='Cliente',
        required=True
    )

    date_start = fields.Date(string='Fecha Inicial', default=lambda self: self._default_date_end() - timedelta(days=89))
    date_end = fields.Date(string='Fecha Final', index=True, help="Período de fecha del reporte",
                           default=lambda self: self._default_date_end())

    # Metadata
    report_generated = fields.Boolean(string="Reporte generado", default=False, copy=False)
    generated_at = fields.Datetime(string="Generado el", readonly=True, copy=False)
    notes = fields.Text(string="Avisos", readonly=True, copy=False)
    data_json = fields.Text(string="Datos del reporte", copy=False)
    summary_html = fields.Html(string="Resumen", compute='_compute_summary_html')

    @api.depends('data_json')
    def _compute_summary_html(self):
        for record in self:
            try:
                data = json.loads(record.data_json or '{}')
                networks = [
                    (label, data[key]) for key, label in NETWORKS
                    if isinstance(data.get(key), dict) and isinstance(data[key].get('totals'), dict)
                ]
            except (ValueError, TypeError, AttributeError):
                networks = []
            record.summary_html = record._render_summary(networks) if networks else False

    def _render_summary(self, networks):
        def row(tag, label, cells):
            return Markup("<tr><th>%s</th>%s</tr>") % (
                label, Markup().join(Markup("<{0} class='text-end'>%s</{0}>".format(tag)) % cell for cell in cells))

        rows = [row('td', label, [f"{d['totals'][key]:,}" if key in d['totals'] else "—" for _name, d in networks])
                for key, label in TOTAL_LABELS if any(key in d['totals'] for _name, d in networks)]
        rows.append(row('td', "Publicaciones", [d.get('publicaciones', 0) for _name, d in networks]))
        rows.append(row('td', "Días con datos", [
            f"{d.get('dias_con_datos', 0)} de {d.get('dias_del_periodo', 0)}" for _name, d in networks]))
        return Markup("<table class='table table-sm'><thead>%s</thead><tbody>%s</tbody></table>") % (
            row('th', "", [name for name, _data in networks]), Markup().join(rows))

    def _default_date_end(self):
        return self.env['gl.social.daily']._last_closed_day()

    @api.constrains('date_start', 'date_end')
    def _check_dates(self):
        for record in self:
            if record.date_start and record.date_end and record.date_start > record.date_end:
                raise ValidationError(_("La fecha inicial no puede ser posterior a la final."))

    def action_generate(self):
        """Completa los días que faltan y resume el rango."""
        self.ensure_one()
        self.check_access('write')
        if not self.date_start or not self.date_end:
            raise ValidationError(_("Indica la fecha inicial y la final."))
        Daily = self.env['gl.social.daily']
        connected = Daily._connected_networks(self.partner_id)
        if not connected:
            raise ValidationError(_("El cliente no tiene ninguna red conectada."))
        errors = Daily._sync_range(
            self.partner_id, self.date_start, self.date_end, deadline=time.monotonic() + GENERATE_SECONDS)
        summary = Daily._range_summary(self.partner_id, self.date_start, self.date_end)
        labels = dict(NETWORKS)
        notes = []
        for network in connected:
            if network in errors:
                notes.append(f"{labels[network]}: {errors[network]}")
            if network == 'tiktok':
                notes.append("TikTok: no entrega métricas por día; solo publicaciones y seguidores desde que se activó.")
            else:
                saved = {row.date for row in Daily.sudo().search([
                    ('partner_id', '=', self.partner_id.id), ('network', '=', network),
                    ('date', '>=', self.date_start), ('date', '<=', self.date_end)])}
                total = (self.date_end - self.date_start).days + 1
                missing = {self.date_start + timedelta(days=i) for i in range(total)} - saved
                oldest, last = Daily._available_range(network, self.date_start, self.date_end)
                too_old = sum(day < oldest for day in missing)
                not_closed = sum(day > last for day in missing)
                pending = len(missing) - too_old - not_closed
                if pending:
                    notes.append(f"{labels[network]}: faltan {pending} días del período.")
                if too_old:
                    notes.append(
                        f"{labels[network]}: {too_old} días son muy antiguos y ya no se pueden pedir "
                        f"(solo se consultan los últimos {HISTORY_DAYS[network]}).")
                if not_closed:
                    notes.append(f"{labels[network]}: {not_closed} días del período todavía no terminan.")
        self.write({
            'report_generated': bool(summary),
            'generated_at': fields.Datetime.now(),
            'notes': "\n".join(notes) or False,
            'data_json': json.dumps(summary, ensure_ascii=False, indent=2) if summary else False,
        })
        return True

    def _action_open(self, xmlid, date_field):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id(xmlid)
        domain = [('partner_id', '=', self.partner_id.id)]
        if self.date_start:
            domain.append((date_field, '>=', self.date_start))
        if self.date_end:
            domain.append((date_field, '<', self.date_end + timedelta(days=1)))
        action['domain'] = domain
        return action

    def action_open_days(self):
        return self._action_open('gl_geniolibre.action_gl_social_daily', 'date')

    def action_open_posts(self):
        return self._action_open('gl_geniolibre.action_gl_social_post', 'published_at')
