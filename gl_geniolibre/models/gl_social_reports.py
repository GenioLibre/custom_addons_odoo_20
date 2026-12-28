import json
import time
from datetime import timedelta

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from ..services.social_http import sanitize_error_message
from .gl_ads_metrics import ADS_ERRORS, PLATFORMS, ads_error_text
from .gl_social_metrics import HISTORY_DAYS, NETWORKS, SYNC_ERRORS

# Margen para que la pantalla responda antes del límite del servidor.
GENERATE_SECONDS = 60
# Nombre en red.social_reporte -> clave propia.
SOURCES = {
    "Facebook": "facebook", "Instagram": "instagram", "TikTok": "tiktok", "LinkedIn": "linkedin",
    "MetaAds": "meta_ads", "GoogleAds": "google_ads",
}
ADS_LABELS = (
    ("spend", "Gasto"), ("impressions", "Impresiones"), ("clicks", "Clics"), ("reach", "Personas alcanzadas"),
    ("total_conversaciones", "Conversaciones iniciadas"), ("conversions", "Conversiones"),
    ("ctr", "CTR (%)"), ("cpc", "Costo por clic"), ("total_campaigns", "Campañas"),
)
TOTAL_LABELS = (
    ("followers", "Seguidores"), ("followers_change", "Cambio de seguidores"), ("followers_gained", "Seguidores nuevos"),
    ("views", "Visualizaciones"), ("views_organic", "Visualizaciones orgánicas"),
    ("views_paid", "Visualizaciones pagadas"), ("reach_daily_average", "Alcance diario promedio"),
    ("reach_daily_max", "Alcance diario máximo"), ("interactions", "Interacciones"),
    ("profile_views", "Visitas al perfil"), ("likes", "Me gusta"), ("comments", "Comentarios"),
    ("shares", "Compartidos"), ("saves", "Guardados"), ("clicks", "Clics"),
    ("posts_views", "Visualizaciones de publicaciones"), ("posts_interactions", "Interacciones de publicaciones"),
    ("posts_likes", "Me gusta de publicaciones"), ("posts_comments", "Comentarios de publicaciones"),
    ("posts_shares", "Compartidos de publicaciones"),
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

    red_ids = fields.Many2many(
        'red.social_reporte', string="Incluir", help="Vacío: todas las redes y anuncios conectados del cliente.")

    # Metadata
    report_generated = fields.Boolean(string="Reporte generado", default=False, copy=False)
    generated_at = fields.Datetime(string="Generado el", readonly=True, copy=False)
    last_scan_at = fields.Datetime(related='partner_id.social_metrics_scanned_at', string="Último escaneo")
    notes = fields.Text(string="Avisos", readonly=True, copy=False)
    data_json = fields.Text(string="Datos del reporte", copy=False)
    report_json = fields.Text(string="Datos del PDF", copy=False)
    summary_html = fields.Html(string="Resumen", compute='_compute_summary_html')

    @api.depends('data_json', 'report_json')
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
            summary = record._render_summary(networks) if networks else Markup()
            record.summary_html = summary + record._render_reach_ranges() + record._render_ads() or False

    def _render_summary(self, networks):
        def row(tag, label, cells):
            return Markup("<tr><th>%s</th>%s</tr>") % (
                label, Markup().join(Markup("<{0} class='text-end'>%s</{0}>".format(tag)) % cell for cell in cells))

        rows = [row('td', label, [f"{d['totals'][key]:,}" if key in d['totals'] else "—" for _name, d in networks])
                for key, label in TOTAL_LABELS if any(key in d['totals'] for _name, d in networks)]
        rows.append(row('td', "Publicaciones", [d.get('publicaciones', 0) for _name, d in networks]))
        rows.append(row('td', "Días con datos", [
            f"{d.get('dias_con_datos', 0)} de {d.get('dias_del_periodo', 0)}" for _name, d in networks]))
        return Markup(
            "<table class='table table-sm'><thead>%s</thead><tbody>%s</tbody></table>"
            "<p class='text-muted'>— : la red no entrega ese dato o no se pudo guardar. No es cero. "
            "Lo de publicaciones es el total acumulado de las publicadas en el período.</p>") % (
            row('th', "", [name for name, _data in networks]), Markup().join(rows))

    def _report_data(self):
        try:
            return json.loads(self.report_json or '{}')
        except ValueError:
            return {}

    def _render_reach_ranges(self):
        ranges = (self._report_data().get('instagram_data') or {}).get('tramos')
        if not ranges:
            return Markup()
        rows = Markup().join(
            Markup("<tr><td>%s a %s</td><td class='text-end'>%s</td><td class='text-end'>%s</td></tr>") % (
                item['desde'], item['hasta'],
                *("—" if item[key] is None else f"{item[key]:,}" for key in ('reach', 'accounts_engaged')))
            for item in ranges)
        return Markup(
            "<h4 class='mt-3'>Instagram: personas únicas por tramo</h4><table class='table table-sm'><thead><tr>"
            "<th>Tramo</th><th class='text-end'>Alcance</th><th class='text-end'>Cuentas que interactuaron</th>"
            "</tr></thead><tbody>%s</tbody></table><p class='text-muted'>No se suman: una misma persona puede "
            "estar en varios tramos.</p>") % rows

    def _render_ads(self):
        report = self._report_data()
        html = Markup()
        for platform, label in PLATFORMS:
            data = report.get(f'{platform}_data')
            if not data:
                continue
            summary = data['summary']
            cards = Markup().join(
                Markup("<tr><th>%s</th><td class='text-end'>%s</td></tr>") % (
                    name, "—" if summary[key] is None else f"{summary[key]:,}")
                for key, name in ADS_LABELS if key in summary)
            campaigns = Markup().join(
                Markup("<tr><td>%s</td>%s</tr>") % (campaign['name'], Markup().join(
                    Markup("<td class='text-end'>%s</td>") % f"{value:,}"
                    for value in (campaign.get('spend', campaign.get('cost')), campaign['impressions'],
                                  campaign['clicks'])))
                for campaign in data['campaigns'])
            html += Markup(
                "<h4 class='mt-3'>%s (%s)</h4><table class='table table-sm'><tbody>%s</tbody></table>"
                "<table class='table table-sm'><thead><tr><th>Campaña</th><th class='text-end'>Gasto</th>"
                "<th class='text-end'>Impresiones</th><th class='text-end'>Clics</th></tr></thead>"
                "<tbody>%s</tbody></table>") % (label, summary['account_currency'] or "sin moneda", cards, campaigns)
        return html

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
        Ads = self.env['gl.ads.daily']
        connected = Daily._connected_networks(self.partner_id)
        platforms = Ads._connected_platforms(self.partner_id)
        labels = dict(NETWORKS + PLATFORMS)
        notes = []
        if self.red_ids:
            wanted = [SOURCES[name] for name in self.red_ids.mapped('name') if name in SOURCES]
            notes += [f"{labels[key]}: el cliente no la tiene conectada."
                      for key in wanted if key not in connected + platforms]
            connected = [key for key in connected if key in wanted]
            platforms = [key for key in platforms if key in wanted]
        if not connected and not platforms:
            raise ValidationError(_("El cliente no tiene ninguna red conectada."))
        deadline = time.monotonic() + GENERATE_SECONDS
        # Los anuncios van primero: son pocas consultas.
        ads_errors = Ads._sync_ads(self.partner_id, self.date_start, self.date_end, platforms, deadline)
        errors = Daily._sync_range(self.partner_id, self.date_start, self.date_end, connected, deadline)
        summary = Daily._range_summary(self.partner_id, self.date_start, self.date_end, connected)
        last = Daily._last_closed_day()
        for platform in platforms:
            if platform in ads_errors:
                notes.append(f"{labels[platform]}: {ads_errors[platform]}")
            saved = Ads.sudo().search_count(
                Ads._ads_domain(self.partner_id, platform, self.date_start, self.date_end)
                + [('level', '=', 'account')])
            missing = (min(self.date_end, last) - self.date_start).days + 1 - saved
            if missing > 0:
                notes.append(f"{labels[platform]}: faltan {missing} días del período.")
        payload = self._build_report(connected, platforms, notes, deadline)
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
            'report_generated': bool(summary or payload),
            'generated_at': fields.Datetime.now(),
            'notes': "\n".join(notes) or False,
            'data_json': json.dumps(summary, ensure_ascii=False, indent=2) if summary else False,
            'report_json': json.dumps(payload, ensure_ascii=False) if payload else False,
        })
        return True

    def _build_report(self, networks, platforms, notes, deadline):
        """Arma los datos del PDF y añade a `notes` lo que quedó sin dato."""
        Daily, Ads = self.env['gl.social.daily'], self.env['gl.ads.daily']
        labels = dict(NETWORKS)
        extras, reach = {}, {}
        for network in networks:
            try:
                extras[network] = Daily._fetch_range_extras(self.partner_id, network, self.date_start, self.date_end)
            except SYNC_ERRORS as exc:
                notes.append(f"{labels[network]}: sin datos de la cuenta. {sanitize_error_message(exc)}")
        for network, extra in extras.items():
            today = extra.get('followers_count', extra.get('follower_count'))
            days = Daily._range_records(self.partner_id, network, self.date_start, self.date_end)[0]
            if today is not None and not any(day._has('followers') for day in days):
                notes.append(
                    f"{labels[network]}: no da seguidores de días pasados y en este período aún no se guardaban. "
                    f"Hoy tiene {today:,}; el PDF muestra ese número.")
        if (extras.get('instagram') or {}).get('tramos'):
            notes.append("Instagram: solo cuenta personas únicas hasta 30 días. El alcance va por tramos, sin sumar.")
        if 'meta_ads' in platforms and Ads.sudo().search_count(
                Ads._ads_domain(self.partner_id, 'meta_ads', self.date_start, self.date_end)
                + [('level', '=', 'adset')], limit=1):
            try:
                reach = Ads._fetch_meta_ads_reach(
                    self.partner_id, self.date_start, min(self.date_end, Daily._last_closed_day()))
            except ADS_ERRORS as exc:
                notes.append(f"Meta Ads: sin alcance del período. {ads_error_text(exc)}")
        payload = self._report_payload(networks, platforms, extras, reach)
        adsets = [adset['adset_id'] for adset in payload['meta_ads_data'].get('adsets', [])]
        if adsets:
            self.env['gl.ads.adset']._refresh(adsets, deadline)
        return payload if any(value for key, value in payload.items() if key.endswith('_data')) else False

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

    def action_open_ads(self):
        return self._action_open('gl_geniolibre.action_gl_ads_daily', 'date')

    def action_open_posts(self):
        return self._action_open('gl_geniolibre.action_gl_social_post', 'published_at')
