import json
import logging
import time
from datetime import date, timedelta

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from ..services.social_http import sanitize_error_message
from .gl_ads_metrics import ADS_ERRORS, PLATFORMS, ads_error_text
from .gl_social_metrics import HISTORY_DAYS, NETWORKS, SETTLE_DAYS, SNAPSHOT_NETWORKS, SYNC_ERRORS

_logger = logging.getLogger(__name__)

# Margen para que la pantalla responda antes del límite del servidor.
GENERATE_SECONDS = 60
MONTHS = ("Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre",
          "Noviembre", "Diciembre")
# Meses que se pueden elegir hacia atrás: los anuncios llegan a 3 años.
MONTH_OPTIONS = 36
# Noches que se insiste con un reporte mensual que quedó incompleto.
AUTO_TRIES = 5
# Al cambiar uno de estos, los datos guardados ya no corresponden: se rehacen.
SOURCE_FIELDS = {"partner_id", "red_ids", "month", "compare_month", "date_start", "date_end"}
# Datos cuyo cambio se da en puntos o unidades: un porcentaje no diría nada.
POINTS = {"engagement_rate", "ctr", "page_post_engagements_rate"}
UNITS = {"followers_change", "followers_diff", "follows_and_unfollows"}
LOWER_IS_BETTER = {"cpc", "cpm", "cpp", "cost_per_conversion"}
NEUTRAL = {"views_paid", "spend", "frequency", "total_campaigns"}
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


def month_bounds(month):
    """'2026-11' -> (1 de noviembre, 30 de noviembre)."""
    start = date(int(month[:4]), int(month[5:]), 1)
    return start, (start + timedelta(days=31)).replace(day=1) - timedelta(days=1)


def month_before(month):
    return f"{month_bounds(month)[0] - timedelta(days=1):%Y-%m}"


def month_label(month):
    return f"{MONTHS[int(month[5:]) - 1]} {month[:4]}"


def change(metric, now, before):
    """Cambio entre dos períodos: {before, text, trend}. None si falta uno de los dos."""
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in (now, before)):
        return None
    if metric in UNITS:
        return {"before": before, "text": "", "trend": ""}
    diff = now - before
    if metric in POINTS:
        text = f"{abs(diff):.2f} puntos" if round(diff, 2) else "igual"
    elif not before:
        text = ""
    else:
        text = f"{abs(diff / before) * 100:.1f} %" if round(diff / before, 3) else "igual"
    if not text or text == "igual":
        return {"before": before, "text": text, "trend": ""}
    good = (diff < 0) if metric in LOWER_IS_BETTER else (diff > 0)
    return {
        "before": before, "text": f"{'▲' if diff > 0 else '▼'} {text}",
        "trend": "" if metric in NEUTRAL else ("up" if good else "down")}


class gl_social_reports(models.Model):
    _name = 'gl.social.reports'
    _rec_name = 'partner_id'
    _description = 'Métricas sociales de un cliente'
    # Un solo registro por cliente: al cambiar el mes se muestra lo guardado de ese mes.
    _order = 'date_end desc, id desc'

    partner_id = fields.Many2one(
        comodel_name='res.partner',
        string='Cliente',
        required=True
    )

    active = fields.Boolean("Activo", default=True, copy=False)
    # Sin default: Odoo se lo pondría también a los resúmenes que ya existen. Va en default_get.
    month = fields.Selection('_month_options', string="Mes del reporte")
    compare_month = fields.Selection(
        '_month_options', string="Comparar con", compute='_compute_compare_month', store=True, readonly=False,
        help="Vacío: sin comparación.")
    # Los resúmenes sin mes son los de antes, con fechas sueltas: se siguen pudiendo ver y rehacer.
    date_start = fields.Date(string='Fecha Inicial', compute='_compute_dates', store=True, readonly=False)
    date_end = fields.Date(string='Fecha Final', index=True, help="Período de fecha del reporte",
                           compute='_compute_dates', store=True, readonly=False)

    red_ids = fields.Many2many(
        'red.social_reporte', string="Incluir", help="Vacío: todas las redes y anuncios conectados del cliente.")

    # Metadata
    report_generated = fields.Boolean(string="Reporte generado", default=False, copy=False)
    generated_at = fields.Datetime(string="Datos obtenidos el", readonly=True, copy=False)
    last_scan_at = fields.Datetime(
        related='partner_id.social_metrics_scanned_at', string="Última revisión",
        help="Cada noche Odoo guarda los seguidores, porque Instagram, TikTok y LinkedIn no los dan hacia atrás.")
    needs_data = fields.Boolean("Falta obtener datos", compute='_compute_needs_data')
    notes = fields.Text(string="Avisos", readonly=True, copy=False)
    data_json = fields.Text(string="Datos del reporte", copy=False)
    report_json = fields.Text(string="Datos del PDF", copy=False)
    # Por período ya pedido: lo que no sale de sumar días (personas únicas, datos de la cuenta), cuándo se
    # pidió (obtained_at) y, si fue el mes del reporte, qué falló (problems) e intentos nocturnos (tries).
    extras_json = fields.Text(copy=False)
    summary_html = fields.Html(string="Resumen", compute='_compute_summary_html')

    @api.model
    def _month_options(self):
        first = fields.Date.context_today(self).replace(day=1)
        options = []
        for _i in range(MONTH_OPTIONS):
            month = f"{first:%Y-%m}"
            options.append((month, month_label(month)))
            first = (first - timedelta(days=1)).replace(day=1)
        return options

    @api.model
    def _last_closed_month(self, settle_days=0):
        """Último mes terminado. Con `settle_days`, también terminado de corregir por las redes."""
        day = self.env['gl.social.daily']._last_closed_day() - timedelta(days=settle_days)
        return f"{(day + timedelta(days=1)).replace(day=1) - timedelta(days=1):%Y-%m}"

    @api.model
    def default_get(self, fields):
        values = super().default_get(fields)
        if 'month' in fields and 'month' not in values:
            values['month'] = self._last_closed_month()
        return values

    @api.depends('month')
    def _compute_compare_month(self):
        for record in self:
            record.compare_month = month_before(record.month) if record.month else False

    @api.depends('month')
    def _compute_dates(self):
        for record in self:
            if record.month:
                record.date_start, record.date_end = month_bounds(record.month)
            else:
                record.date_start, record.date_end = record.date_start, record.date_end

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if 'month' not in vals and (vals.get('date_start') or vals.get('date_end')):
                vals['month'] = False
        records = super().create(vals_list)
        for record in records:
            other = self.sudo().with_context(active_test=False).search([
                ('partner_id', '=', record.partner_id.id), ('id', '!=', record.id)], limit=1)
            if other:
                raise ValidationError(_(
                    "%s ya está en Métricas Sociales, archivado. Búscalo con el filtro Archivados y desarchívalo.",
                    record.partner_id.display_name))
        for record, vals in zip(records, vals_list):
            if record.month and 'report_json' not in vals:
                record._rebuild()
        return records

    def write(self, vals):
        result = super().write(vals)
        if SOURCE_FIELDS & vals.keys() and 'report_json' not in vals:
            if 'partner_id' in vals:
                super().write({'extras_json': False})
            for record in self:
                if record.month or record.report_generated:
                    record._rebuild()
        return result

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
        compare = self._report_data().get('compare') or {}

        def from_posts(key, data):
            """La red no da el total de la cuenta, pero sí el de cada publicación."""
            return key not in data['totals'] and f"posts_{key}" in data['totals']

        def has_row(key):
            if key.startswith("posts_"):  # Si ya salió arriba en todas las redes, no se repite.
                return any(key in d['totals'] and key[6:] in d['totals'] for _name, d in networks)
            return any(key in d['totals'] or from_posts(key, d) for _name, d in networks)

        def cell(key, name, data):
            mark = Markup("<br/><small class='text-muted'>de sus publicaciones</small>") if from_posts(
                key, data) else ""
            if mark:
                key = f"posts_{key}"
            if key not in data['totals']:
                return "—"
            value = data['totals'][key]
            network = next(k for k, label in NETWORKS if label == name)
            delta = change(key, value, (compare.get('totals') or {}).get(network, {}).get(key))
            if not delta:
                return Markup("%s%s") % (f"{value:,}", mark)
            return Markup("%s%s<br/><small class='text-muted'>antes %s</small> <small class='%s'>%s</small>") % (
                f"{value:,}", mark, f"{delta['before']:,}",
                {"up": "text-success", "down": "text-danger"}.get(delta['trend'], "text-muted"), delta['text'])

        def row(tag, label, cells):
            return Markup("<tr><th>%s</th>%s</tr>") % (
                label, Markup().join(Markup("<{0} class='text-end'>%s</{0}>".format(tag)) % cell for cell in cells))

        rows = [row('td', label, [cell(key, name, d) for name, d in networks])
                for key, label in TOTAL_LABELS if has_row(key)]
        rows.append(row('td', "Publicaciones", [d.get('publicaciones', 0) for _name, d in networks]))
        rows.append(row('td', "Días con datos", [
            f"{d.get('dias_con_datos', 0)} de {d.get('dias_del_periodo', 0)}" for _name, d in networks]))
        title = Markup("<h4>%s</h4>") % self._period_title() if self.month else Markup()
        if compare:
            title += Markup(
                "<p class='text-muted mb-2'><span class='text-success'>Verde</span>: mejoró. "
                "<span class='text-danger'>Rojo</span>: empeoró. Gris: cambió, pero no es bueno ni malo; "
                "las visualizaciones pagadas dependen de lo que se invierte en anuncios.</p>")
        return title + Markup(
            "<table class='table table-sm'><thead>%s</thead><tbody>%s</tbody></table>"
            "<p class='text-muted'>— : la red no entrega ese dato o no se pudo guardar. No es cero. "
            "Seguidores: los de la fecha final del período; el cambio es contra el cierre del período anterior. "
            "Lo de publicaciones es el total acumulado de las publicadas en el período%s.</p>") % (
            row('th', "", [name for name, _data in networks]), Markup().join(rows),
            "; las del mes anterior tuvieron más tiempo para crecer" if compare else "")

    def _period_title(self):
        # De lo guardado, no de hoy: un preliminar lo sigue siendo hasta volver a obtener datos.
        report = self._report_data()
        title = (report.get('month_label') or month_label(self.month)) + (
            " (preliminar)" if report.get('partial') else "")
        return f"{title}, comparado con {report['compare']['label']}" if report.get('compare') else title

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
        deltas = report.get('deltas') or {}
        for platform, label in PLATFORMS:
            data = report.get(f'{platform}_data')
            if not data:
                continue
            summary = data['summary']
            cards = Markup().join(
                Markup("<tr><th>%s</th><td class='text-end'>%s</td><td class='text-muted'>%s</td></tr>") % (
                    name, "—" if summary[key] is None else f"{summary[key]:,}",
                    "antes {before:,} {text}".format(**deltas[f'{platform}_data.summary.{key}'])
                    if f'{platform}_data.summary.{key}' in deltas else "")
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

    @api.constrains('partner_id', 'active')
    def _check_one_per_partner(self):
        for record in self.filtered('active'):
            if self.sudo().search_count([
                    ('partner_id', '=', record.partner_id.id), ('id', '!=', record.id)], limit=1):
                raise ValidationError(_(
                    "%s ya está en Métricas Sociales. Abre su registro y cambia ahí el mes.",
                    record.partner_id.display_name))

    @api.onchange('partner_id', 'red_ids', 'month', 'compare_month')
    def _onchange_show_saved(self):
        """Al elegir otro mes se ve enseguida lo guardado, sin consultar a las redes."""
        if self.partner_id and self.partner_id != self._origin.partner_id:
            self.extras_json = False
        self.update(self._rebuild_vals())

    @api.constrains('date_start', 'date_end')
    def _check_dates(self):
        for record in self:
            if record.date_start and record.date_end and record.date_start > record.date_end:
                raise ValidationError(_("La fecha inicial no puede ser posterior a la final."))

    # ------------------------------------------------------------------
    # Períodos
    # ------------------------------------------------------------------
    def _extras(self):
        try:
            return json.loads(self.extras_json or '{}')
        except ValueError:
            return {}

    @api.model
    def _is_settled(self, state, month):
        """Si los datos del mes se pidieron cuando las redes ya no lo corregían."""
        obtained = fields.Datetime.to_datetime((state or {}).get('obtained_at') or False)
        return bool(obtained) and self.env['gl.social.daily']._last_closed_day(
            obtained) >= month_bounds(month)[1] + timedelta(days=SETTLE_DAYS)

    def _periods(self, month=None, live=False):
        """(principal, comparación o None). `end` es lo que ya se puede pedir; `month_end`, el fin real.
        Sin `live`, un mes que solo tiene datos preliminares se muestra hasta el día en que se pidieron.

        Un mes en curso se compara con los mismos días del otro mes: si no, siempre parecería peor."""
        self.ensure_one()
        last = self.env['gl.social.daily']._last_closed_day()
        month = month or self.month
        if not month:
            return {"start": self.date_start, "end": self.date_end, "label": "", "partial": False}, None
        start, month_end = month_bounds(month)
        end = max(start, min(month_end, last))
        if not live:
            extras = self._extras()
            if f"{start}_{month_end}" not in extras:
                saved = [date.fromisoformat(key[11:]) for key, state in extras.items()
                         if key[:10] == str(start) and 'problems' in state]
                end = min(end, max(saved, default=end))
        partial = end < month_end or last < start
        main = {"start": start, "end": end, "label": month_label(month), "partial": partial}
        compare_month = self.compare_month if month == self.month else month_before(month)
        if not compare_month or compare_month == month:
            return main, None
        before, before_end = month_bounds(compare_month)
        label = month_label(compare_month)
        if partial:
            before_end = min(before_end, before + (end - start))
            label = f"{label} (1 al {before_end.day})"
        if before_end > last:
            return main, None
        return main, {"start": before, "end": before_end, "label": label, "partial": False}

    @staticmethod
    def _period_key(period):
        return f"{period['start']}_{period['end']}"

    def _sources(self):
        """(redes, plataformas de anuncios, avisos) según lo conectado y lo elegido en Incluir."""
        connected = self.env['gl.social.daily']._connected_networks(self.partner_id)
        platforms = self.env['gl.ads.daily']._connected_platforms(self.partner_id)
        notes = []
        if self.red_ids:
            labels = dict(NETWORKS + PLATFORMS)
            wanted = [SOURCES[name] for name in self.red_ids.mapped('name') if name in SOURCES]
            notes = [f"{labels[key]}: el cliente no la tiene conectada."
                     for key in wanted if key not in connected + platforms]
            connected = [key for key in connected if key in wanted]
            platforms = [key for key in platforms if key in wanted]
        return connected, platforms, notes

    # ------------------------------------------------------------------
    # Obtener: lo único que consulta a las redes
    # ------------------------------------------------------------------
    def action_generate(self):
        """Botón «Obtener Datos»: completa este mismo registro con lo que hay hasta hoy."""
        self.ensure_one()
        self.check_access('write')
        if not self.date_start or not self.date_end:
            raise ValidationError(_("Elige el mes del reporte."))
        connected, platforms, _notes = self._sources()
        if not connected and not platforms:
            raise ValidationError(_("El cliente no tiene ninguna red conectada."))
        self._obtain(time.monotonic() + GENERATE_SECONDS)
        return True

    @api.depends('partner_id', 'red_ids', 'month', 'compare_month', 'date_start', 'date_end', 'extras_json')
    def _compute_needs_data(self):
        """El botón sale solo si pedir datos serviría de algo: con el mes ya completo, no."""
        for record in self:
            record.needs_data = bool(record.partner_id and record.date_start and record.date_end) and (
                record._is_missing_data())

    def _is_missing_data(self):
        networks, platforms, _notes = self._sources()
        extras = self._extras()
        main, compare = self._periods()
        state = extras.get(self._period_key(main))
        if main['partial'] or not state or state.get('problems') or (
                self.month and not self._is_settled(state, self.month)):
            return True
        for period in filter(None, (main, compare)):
            if self._period_key(period) not in extras or any(
                    self._coverage(source, period)[0] for source in networks + platforms if source != 'tiktok'):
                return True
        return False

    def _obtain(self, deadline, month=None):
        """Pide los datos de `month` (el elegido, si no se indica) y los guarda junto a los de otros meses."""
        self.ensure_one()
        Daily, Ads = self.env['gl.social.daily'], self.env['gl.ads.daily']
        connected, platforms, _notes = self._sources()
        labels = dict(NETWORKS + PLATFORMS)
        problems, extras = [], self._extras()
        now = fields.Datetime.to_string(fields.Datetime.now())
        periods = [period for period in self._periods(month, live=True) if period]
        for period in periods:
            # Los anuncios van primero: son pocas consultas.
            errors = Ads._sync_ads(self.partner_id, period['start'], period['end'], platforms, deadline)
            errors.update(Daily._sync_range(self.partner_id, period['start'], period['end'], connected, deadline))
            problems += [f"{labels[key]}: {text}" for key, text in errors.items()]
            key = self._period_key(period)
            # Lo que esta vez no llegó conserva lo de antes.
            extras[key] = {**extras.get(key, {}), **self._fetch_extras(connected, platforms, period, problems),
                           'obtained_at': now}
        keys = [self._period_key(period) for period in periods]
        extras[keys[0]]['problems'] = problems
        for key in set(extras) - set(keys):
            # Los preliminares viejos de un mes sobran cuando llega uno más nuevo.
            start, end = map(date.fromisoformat, key.split('_'))
            if end != month_bounds(f"{start:%Y-%m}")[1] and any(other[:10] == key[:10] for other in keys):
                del extras[key]
        self.extras_json = json.dumps(extras, ensure_ascii=False)
        self._rebuild()
        adsets = [adset['adset_id'] for adset in (self._report_data().get('meta_ads_data') or {}).get('adsets', [])]
        if adsets:
            self.env['gl.ads.adset']._refresh(adsets, deadline)

    def _fetch_extras(self, networks, platforms, period, problems):
        """Lo que no sale de sumar días."""
        Daily, Ads = self.env['gl.social.daily'], self.env['gl.ads.daily']
        labels = dict(NETWORKS)
        result = {}
        for network in networks:
            if period['end'] < Daily._available_range(network, period['start'], period['end'])[0] and (
                    network == 'instagram'):
                continue  # Instagram ya no lo da.
            try:
                result[network] = Daily._fetch_range_extras(self.partner_id, network, period['start'], period['end'])
            except SYNC_ERRORS as exc:
                problems.append(f"{labels[network]}: sin datos de la cuenta. {sanitize_error_message(exc)}")
        if 'meta_ads' in platforms and Ads.sudo().search_count(
                Ads._ads_domain(self.partner_id, 'meta_ads', period['start'], period['end'])
                + [('level', '=', 'adset')], limit=1):
            try:
                reach = Ads._fetch_meta_ads_reach(
                    self.partner_id, period['start'], min(period['end'], Daily._last_closed_day()))
                result['meta_ads'] = [[*key, value] for key, value in reach.items()]
            except ADS_ERRORS as exc:
                problems.append(f"Meta Ads: sin alcance del período. {ads_error_text(exc)}")
        return result

    # ------------------------------------------------------------------
    # Rehacer: solo con lo guardado, sin consultar a nadie
    # ------------------------------------------------------------------
    def _coverage(self, source, period):
        """(faltan, muy antiguos, sin terminar): días del período sin datos guardados."""
        Daily, Ads = self.env['gl.social.daily'], self.env['gl.ads.daily']
        start, end = period['start'], period['end']
        days = {start + timedelta(days=i) for i in range((end - start).days + 1)}
        if source in dict(PLATFORMS):
            saved = Ads.sudo().search(Ads._ads_domain(self.partner_id, source, start, end) + [
                ('level', '=', 'account')])
            last = Daily._last_closed_day()
            return len({day for day in days if day <= last} - set(saved.mapped('date'))), 0, 0
        saved = Daily._range_records(self.partner_id, source, start, end)[0].filtered(lambda day: day._has_day_data())
        missing = days - set(saved.mapped('date'))
        oldest, last = Daily._available_range(source, start, end)
        too_old = sum(day < oldest for day in missing)
        not_closed = sum(day > last for day in missing)
        return len(missing) - too_old - not_closed, too_old, not_closed

    def _rebuild(self):
        """Arma la tabla y el PDF con lo que ya está en Odoo."""
        self.ensure_one()
        if self.partner_id and self.date_start and self.date_end:
            self.write(self._rebuild_vals())

    def _rebuild_vals(self):
        if not self.partner_id or not self.date_start or not self.date_end:
            return {'report_generated': False, 'generated_at': False, 'notes': False, 'data_json': False,
                    'report_json': False}
        Daily = self.env['gl.social.daily']
        labels = dict(NETWORKS + PLATFORMS)
        networks, platforms, notes = self._sources()
        main, compare = self._periods()
        extras = self._extras()
        obtained = self._period_key(main) in extras
        extra = extras.get(self._period_key(main)) or {}
        summary = Daily._range_summary(self.partner_id, main['start'], main['end'], networks)
        if main['partial']:
            over = month_bounds(self.month)[1] <= Daily._last_closed_day()
            notes.append(f"Preliminar: {main['label']} {'ya terminó y falta completarlo' if over else 'todavía no termina'}."
                         f" Datos hasta el {main['end']:%d/%m/%Y}.")
        notes += extra.get('problems') or []
        gaps = {}
        for source in networks + platforms:
            if source == 'tiktok':
                notes.append("TikTok: no entrega métricas por día; solo publicaciones y seguidores desde que se activó.")
                gaps[source] = not obtained and not (summary.get('tiktok') or {}).get('publicaciones')
                continue
            pending, too_old, not_closed = self._coverage(source, main)
            gaps[source] = bool(pending or too_old)
            if pending:
                notes.append(f"{labels[source]}: faltan {pending} días del período.")
            if too_old:
                notes.append(
                    f"{labels[source]}: {too_old} días son muy antiguos y ya no se pueden pedir "
                    f"(solo se consultan los últimos {HISTORY_DAYS[source]}).")
            if not_closed:
                notes.append(f"{labels[source]}: {not_closed} días del período todavía no terminan.")
        for network in networks:
            followers = Daily._range_followers(self.partner_id, network, main['start'], main['end'])
            if not followers and (summary.get(network) or extra.get(network)):
                notes.append(
                    f"{labels[network]}: sin seguidores al {main['end']:%d/%m/%Y}. Ese día no se guardaron"
                    + (" y la red solo da los de hoy." if network in SNAPSHOT_NETWORKS else "."))
            elif followers and followers['date'] < main['end']:
                notes.append(
                    f"{labels[network]}: los seguidores son del {followers['date']:%d/%m/%Y}, "
                    f"el día guardado más cercano al {main['end']:%d/%m/%Y}.")
        if not self.month and (extra.get('instagram') or {}).get('tramos'):
            notes.append("Instagram: solo cuenta personas únicas hasta 30 días. El alcance va por tramos, sin sumar.")
        payload = self._report_payload(networks, platforms, extra, main)
        if compare:
            before = extras.get(self._period_key(compare)) or {}
            totals = Daily._range_summary(self.partner_id, compare['start'], compare['end'], networks)
            skipped = []
            for source in networks + platforms:
                if source == 'tiktok':
                    gap = self._period_key(compare) not in extras and not (
                        totals.get('tiktok') or {}).get('publicaciones')
                else:
                    gap = any(self._coverage(source, compare)[:2])
                if gap or gaps[source]:
                    skipped.append(source)
            if skipped:
                notes.append("Sin comparación, porque faltan días en uno de los dos meses: %s." % ", ".join(
                    labels[source] for source in skipped))
            payload['compare'] = {"label": compare['label'], "totals": {
                network: data['totals'] for network, data in totals.items() if network not in skipped}}
            payload['deltas'] = self._deltas(
                payload, self._report_payload(networks, platforms, before, compare), skipped)
        if self.month:
            payload.update(month_label=main['label'], partial=main['partial'])
            if not obtained and (any(gaps.values()) or not summary):
                notes.append("Toca Obtener Datos para traer lo que falta.")
        has_data = any(value for key, value in payload.items() if key.endswith('_data'))
        return {
            'report_generated': bool(summary or has_data),
            'generated_at': extra.get('obtained_at') or False,
            'notes': "\n".join(dict.fromkeys(notes)) or False,
            'data_json': json.dumps(summary, ensure_ascii=False, indent=2) if summary else False,
            'report_json': json.dumps(payload, ensure_ascii=False) if has_data else False,
        }

    @api.model
    def _deltas(self, now, before, skipped):
        """{'facebook_data.totals.page_media_view': cambio} de cada tarjeta del PDF."""
        result = {}
        for source, blocks in (
                ("facebook", ("totals",)), ("instagram", ("totals", "account_metrics")),
                ("tiktok", ("resumen", "user")), ("linkedin", ("totals",)),
                ("meta_ads", ("summary",)), ("google_ads", ("summary",))):
            section, old = now.get(f"{source}_data"), before.get(f"{source}_data")
            if not section or not old or source in skipped:
                continue
            for block in blocks:
                for metric, value in section[block].items():
                    path = f"{block}.{metric}"
                    # Del perfil y la cuenta, solo los seguidores tienen historia; lo demás es de hoy.
                    if block in ("user", "account_metrics") and metric not in ("follower_count", "followers_count"):
                        continue
                    rate = "page_post_engagements_rate" if source == "linkedin" and (
                        metric == "page_post_engagements") else metric
                    delta = change(rate, value, old[block].get(metric))
                    if delta:
                        result[f"{source}_data.{path}"] = delta
        return result

    # ------------------------------------------------------------------
    # Reporte mensual automático
    # ------------------------------------------------------------------
    @api.model
    def _monthly_due(self, partners, tonight):
        """Clientes a los que les falta el último mes cerrado."""
        month = self._last_closed_month(SETTLE_DAYS)

        def due(partner):
            state = self._of_partner(partner)._month_state(month)
            if not self._is_settled(state, month):
                return True
            return bool(state.get('problems')) and state.get('tries', 0) < AUTO_TRIES and (
                fields.Datetime.to_datetime(state['obtained_at']) < tonight)
        return partners.filtered(due)

    @api.model
    def _of_partner(self, partner):
        return self.search([('partner_id', '=', partner.id)], limit=1)

    def _month_state(self, month):
        """Lo guardado del mes entero; {} si solo hay datos preliminares o nada."""
        return self._extras().get("%s_%s" % month_bounds(month)) or {}

    @api.model
    def _monthly_generate(self, partner, deadline):
        """Completa el registro del cliente con el último mes cerrado. Nunca crea otro."""
        month = self._last_closed_month(SETTLE_DAYS)
        report = self._of_partner(partner)
        if not report:
            return
        try:
            partner._tiktok_fresh_token()  # Fuera del savepoint: si algo falla, el token nuevo no se pierde.
        except ValidationError:
            pass  # El reporte lo vuelve a intentar y deja el aviso.
        try:
            with self.env.cr.savepoint():
                if not self._is_settled(report._month_state(month), month):
                    # Mes nuevo: se muestra. En los reintentos se respeta el mes que alguien haya elegido.
                    report.write({'month': month, 'compare_month': month_before(month)})
                report._obtain(deadline, month)
                extras = report._extras()
                state = extras["%s_%s" % month_bounds(month)]
                state['tries'] = state.get('tries', 0) + 1
                report.extras_json = json.dumps(extras, ensure_ascii=False)
        except Exception:  # Un cliente con problemas no debe frenar a los demás.
            _logger.exception("Reporte mensual %s del cliente %s", month, partner.id)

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
