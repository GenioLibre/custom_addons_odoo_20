# -*- coding: utf-8 -*-
"""Histórico propio de métricas sociales: una fila por cliente, red y día, y otra
por publicación. Al pedir un rango solo se consultan los días que faltan."""
import io
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time as day_time, timedelta, timezone
from itertools import islice
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests
from PIL import Image
from PIL import WebPImagePlugin  # noqa: F401  Odoo no carga este formato, y TikTok lo usa

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.binary import BinaryBytes

from ..services.social_http import request_with_retries, response_error_message, sanitize_error_message
from .project_marketing import _meta_error_text, _meta_request
from .res_config_settings import get_linkedin_api_version

_logger = logging.getLogger(__name__)

NETWORKS = [("facebook", "Facebook"), ("instagram", "Instagram"), ("tiktok", "TikTok"), ("linkedin", "LinkedIn")]
# Meta cierra sus días a medianoche del Pacífico.
META_TZ = ZoneInfo("America/Los_Angeles")
# Días hacia atrás que se piden a cada red. TikTok no da métricas por día: solo la foto de hoy.
HISTORY_DAYS = {"facebook": 365, "instagram": 90, "linkedin": 360, "tiktok": 1}
# Días por tramo. Instagram solo da totales: cada día es una consulta, varias a la vez.
CHUNK_DAYS = {"facebook": 85, "instagram": 10, "linkedin": 85, "tiktok": 1}
# Las redes ajustan los números recientes: un día se da por cerrado a los 3 días.
SETTLE_DAYS = 3
# Noches sin guardar que se toleran al buscar los seguidores de una fecha.
FOLLOWERS_MARGIN_DAYS = 3
POST_SETTLE_DAYS = 30
# Una publicación recién consultada no se repite: así un corte por tiempo avanza al reintentar.
POST_FRESH_HOURS = 6
HTTP_TIMEOUT = 30
# Franja del escaneo nocturno: termina antes de Publicaciones Paga, que corre a las 23:00.
SCAN_START, SCAN_STOP = day_time(22, 0), day_time(22, 55)
MAX_PAGES = 50
PARALLEL_REQUESTS = 5
# No dan los seguidores de días pasados: se guardan cada noche.
SNAPSHOT_NETWORKS = ("instagram", "tiktok", "linkedin")
# Tiempo mínimo para empezar un reporte mensual en un turno ya empezado.
MONTH_SECONDS = 45
PICTURE_MAX_BYTES = 15 * 1024 * 1024
PICTURE_SIZE = (480, 480)
# Instagram va al final: hace muchas consultas y dejaría sin tiempo a las demás.
SYNC_ORDER = ("facebook", "linkedin", "tiktok", "instagram")
SYNC_ERRORS = (ValidationError, requests.exceptions.RequestException, ValueError, TypeError, KeyError, AttributeError)

SUM_METRICS = (
    "followers_gained", "views", "views_paid", "profile_views", "interactions", "likes", "comments", "shares", "saves", "clicks",
)
DAY_METRICS = ("followers", "reach", *SUM_METRICS)
POST_METRICS = ("views", "reach", "interactions", "likes", "comments", "shares", "saves", "clicks")

FACEBOOK_METRICS = {
    "page_media_view": "views", "page_total_media_view_unique": "reach",
    "page_post_engagements": "interactions", "page_follows": "followers", "page_views_total": "profile_views",
}
INSTAGRAM_METRICS = {
    "reach": "reach", "views": "views", "profile_views": "profile_views", "total_interactions": "interactions",
    "likes": "likes", "comments": "comments", "shares": "shares", "saves": "saves", "profile_links_taps": "clicks",
}
INSTAGRAM_POST_METRICS = {
    "views": "views", "reach": "reach", "total_interactions": "interactions", "likes": "likes",
    "comments": "comments", "shares": "shares", "saved": "saves",
}


# Personas únicas: solo valen pedidas para todo el período (máximo 30 días por consulta).
INSTAGRAM_RANGE_METRICS = ("reach", "accounts_engaged", "follows_and_unfollows")
INSTAGRAM_RANGE_DAYS = 30


class PartialDays(ValidationError):
    """Parte de los días falló: `rows` trae los que sí llegaron."""

    def __init__(self, message, rows):
        super().__init__(message)
        self.rows = rows


def _utc(value):
    """Fecha y hora de una API convertida a UTC sin zona, como la guarda Odoo."""
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc).replace(tzinfo=None)
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").astimezone(timezone.utc).replace(tzinfo=None)


def _utc_ts(day):
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())


def _meta_ts(day):
    return int(datetime(day.year, day.month, day.day, tzinfo=META_TZ).timestamp())


def _meta_get(url, params=None):
    status, payload = _meta_request("GET", url, params=params)
    if status != 200:
        raise ValidationError(f"Meta: {sanitize_error_message(_meta_error_text(payload))}")
    return payload


def _meta_insights(url, metrics, params, rejected=None):
    """Pide varias métricas juntas. Si Meta rechaza alguna (código 100) las pide
    una por una y descarta solo las rechazadas; cualquier otro error se propaga.
    `rejected` recuerda las rechazadas para no repetir ese trabajo en cada consulta."""
    metrics = [metric for metric in metrics if metric not in (rejected or ())]
    status, payload = _meta_request("GET", url, params={**params, "metric": ",".join(metrics)})
    if status == 200:
        return payload.get("data") or []
    if (payload.get("error") or {}).get("code") != 100:
        raise ValidationError(f"Meta: {sanitize_error_message(_meta_error_text(payload))}")
    if len(metrics) == 1:
        return []
    found = {metric: _meta_insights(url, [metric], params) for metric in metrics}
    # Si no llegó ninguna, el problema es de esta consulta y no de las métricas.
    if rejected is not None and any(found.values()):
        rejected.update(metric for metric, items in found.items() if not items)
    return [item for items in found.values() for item in items]


def _meta_insights_parallel(requests_list, metrics, rejected):
    """Consulta varias URL a la vez. Devuelve, en orden, la lista de métricas o el
    error de cada una. La primera va sola para saber qué métricas rechaza Meta."""
    def fetch(request):
        try:
            return _meta_insights(request[0], metrics, request[1], rejected)
        except SYNC_ERRORS as exc:
            return exc

    if not requests_list:
        return []
    first = fetch(requests_list[0])
    # Los hilos solo hacen HTTP: nunca tocan la base de datos.
    with ThreadPoolExecutor(PARALLEL_REQUESTS) as pool:
        return [first, *pool.map(fetch, requests_list[1:])]


def _insight_value(item):
    total = item.get("total_value")
    if isinstance(total, dict):
        return total.get("value")
    values = item.get("values") or []
    return values[0].get("value") if values else None


def _facebook_paid_values(items):
    """{end_time: vistas que vienen de anuncios} del corte is_from_ads. Meta omite los
    valores en cero. Sin la marca del corte devuelve None: es "sin dato", no cero."""
    paid = {}
    marked = False
    for item in items:
        for value in item.get("values") or []:
            entries = value["value"] if isinstance(value.get("value"), list) else [value]
            for entry in entries:
                flag = entry.get("is_from_ads", value.get("is_from_ads", item.get("is_from_ads")))
                if flag is None or not isinstance(entry.get("value"), (int, float)):
                    continue
                marked = True
                if str(flag).lower() in ("1", "true"):
                    paid[value["end_time"]] = paid.get(value["end_time"], 0) + entry["value"]
    if items and not marked:
        _logger.warning("Corte is_from_ads con un formato desconocido: %s", str(items)[:300])
    return paid if marked else None


def _instagram_paid_views(items):
    """Visualizaciones de anuncios del corte media_product_type, o None si no llegó."""
    for item in items:
        total = item.get("total_value") or {}
        if total.get("value") == 0:
            return 0
        for breakdown in total.get("breakdowns") or []:
            if "results" in breakdown:
                return sum(
                    int(result.get("value") or 0) for result in breakdown["results"]
                    if "AD" in (result.get("dimension_values") or []))
    return None


def download_picture(url):
    """Copia de una imagen en JPEG pequeño (el PDF no lee WEBP), o None si no se pudo.
    Los enlaces de las redes vencen: por eso se guarda la copia."""
    if not (url or "").startswith("https://"):
        return None
    try:
        with requests.request("GET", url, timeout=10, stream=True) as response:
            if response.status_code != 200:
                return None
            content = b""
            for block in response.iter_content(65536):
                content += block
                if len(content) > PICTURE_MAX_BYTES:
                    return None
        with Image.open(io.BytesIO(content)) as picture:
            picture.thumbnail(PICTURE_SIZE)
            picture = picture.convert("RGBA")
            canvas = Image.new("RGB", picture.size, "white")
            canvas.paste(picture, mask=picture.getchannel("A"))
        output = io.BytesIO()
        canvas.save(output, "JPEG", quality=82)
        return output.getvalue()
    except (requests.exceptions.RequestException, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        _logger.info("No se pudo copiar una imagen: %s", sanitize_error_message(exc))
        return None


def _linkedin_post_type(post):
    content = post.get("content") or {}
    images = (content.get("multiImage") or {}).get("images") or []
    if images:
        return "Carrusel" if len(images) > 1 else "Imagen"
    if content.get("carousel"):
        return "Carrusel"
    if content.get("article"):
        return "Enlace"
    media_id = ((content.get("media") or {}).get("id") or "").lower()
    for kind, label in (("video", "Video"), ("image", "Imagen"), ("document", "Documento")):
        if f":{kind}:" in media_id:
            return label
    return "Post"


def _linkedin_image_urn(post):
    content = post.get("content") or {}
    candidates = [
        *(image.get("id") for image in (content.get("multiImage") or {}).get("images") or []),
        (content.get("article") or {}).get("thumbnail"),
        (content.get("media") or {}).get("id"),
        *((card.get("media") or {}).get("id") for card in (content.get("carousel") or {}).get("cards") or []),
    ]
    for urn in candidates:
        urn = urn.get("id") if isinstance(urn, dict) else urn
        if urn and ":image:" in urn.lower():
            return urn
    return None


class GlSocialMetricMixin(models.AbstractModel):
    _name = "gl.social.metric.mixin"
    _description = "Métricas sociales comunes"

    partner_id = fields.Many2one("res.partner", string="Cliente", required=True, index=True, ondelete="cascade")
    network = fields.Selection(NETWORKS, string="Red", required=True, index=True)
    views = fields.Integer("Visualizaciones")
    reach = fields.Integer("Alcance", aggregator="avg", help="Personas únicas. No se puede sumar entre días.")
    interactions = fields.Integer("Interacciones")
    likes = fields.Integer("Me gusta")
    comments = fields.Integer("Comentarios")
    shares = fields.Integer("Compartidos")
    saves = fields.Integer("Guardados")
    clicks = fields.Integer("Clics")
    unavailable = fields.Char("Sin dato (técnico)", readonly=True)
    unavailable_label = fields.Char(
        "Sin dato", compute="_compute_unavailable_label",
        help="Métricas que la red no entregó. Se ven en 0, pero no son un cero real.")
    fetched_at = fields.Datetime("Consultado", required=True)

    @api.depends("unavailable")
    def _compute_unavailable_label(self):
        for record in self:
            names = (record.unavailable or "").split(",")
            record.unavailable_label = ", ".join(self._fields[n].string for n in names if n in self._fields) or False

    def _has(self, metric):
        self.ensure_one()
        return metric not in (self.unavailable or "").split(",")

    def _has_day_data(self):
        """False si del día solo se guardaron los seguidores: lo demás aún no se pidió. TikTok no da más."""
        return self.network == "tiktok" or any(self._has(m) for m in DAY_METRICS if m != "followers")

    def _metric_vals(self, metrics, values):
        """Separa lo que llegó de lo que falta, sin perder un dato ya guardado."""
        got = {m: int(values[m]) for m in metrics if values.get(m) is not None}
        missing = [m for m in metrics if m not in got and not (self and self._has(m))]
        return {**got, "unavailable": ",".join(missing) or False, "fetched_at": fields.Datetime.now()}


class GlSocialDaily(models.Model):
    _name = "gl.social.daily"
    _inherit = "gl.social.metric.mixin"
    _description = "Métricas sociales por día"
    _order = "date desc, partner_id, network"
    _rec_name = "date"

    date = fields.Date("Día", required=True, index=True)
    followers = fields.Integer("Seguidores", aggregator="max")
    followers_gained = fields.Integer("Seguidores nuevos")
    profile_views = fields.Integer("Visitas al perfil")
    views_paid = fields.Integer("Visualizaciones pagadas", help="Las que vienen de anuncios.")
    views_organic = fields.Integer("Visualizaciones orgánicas", compute="_compute_views_organic", store=True)

    @api.depends("views", "views_paid", "unavailable")
    def _compute_views_organic(self):
        for day in self:
            known = day._has("views") and day._has("views_paid")
            day.views_organic = day.views - day.views_paid if known else 0

    _day_unique = models.Constraint(
        "unique(partner_id, network, date)", "Ya existe ese día para el cliente y la red.",
    )

    # ------------------------------------------------------------------
    # Qué falta
    # ------------------------------------------------------------------
    @api.model
    def _last_closed_day(self, moment=None):
        """Último día ya terminado en todas las redes (incluido el Pacífico)."""
        return ((moment or fields.Datetime.now()) - timedelta(hours=10)).date() - timedelta(days=1)

    @api.model
    def _connected_networks(self, partner):
        partner = partner.sudo()
        icp = self.env["ir.config_parameter"].sudo()
        checks = {
            "facebook": partner.facebook_page_id and partner.facebook_page_access_token,
            "instagram": partner.instagram_page_id and partner.facebook_page_access_token,
            "tiktok": partner.tiktok_access_token,
            "linkedin": partner.id_linkedin_organization and icp.get_str("linkedin.access_token"),
        }
        return [network for network, _label in NETWORKS if checks[network]]

    @api.model
    def _available_range(self, network, date_from, date_to):
        last = self._last_closed_day()
        return max(date_from, last - timedelta(days=HISTORY_DAYS[network] - 1)), min(date_to, last)

    @api.model
    def _pending_days(self, partner, network, date_from, date_to):
        """Días del rango sin guardar, o guardados antes de que la red cerrara sus números."""
        date_from, date_to = self._available_range(network, date_from, date_to)
        rows = self.sudo().search([
            ("partner_id", "=", partner.id), ("network", "=", network),
            ("date", ">=", date_from), ("date", "<=", date_to),
        ])
        done = {r.date for r in rows if self._last_closed_day(r.fetched_at) >= r.date + timedelta(days=SETTLE_DAYS)}
        days = (date_from + timedelta(days=i) for i in range((date_to - date_from).days + 1))
        return [day for day in days if day not in done]

    @api.model
    def _chunks(self, days, size):
        """Tramos de días seguidos, del más reciente al más antiguo."""
        chunks = []
        for day in sorted(days, reverse=True):
            if chunks and chunks[-1][0] - day == timedelta(days=1) and (chunks[-1][1] - day).days < size:
                chunks[-1][0] = day
            else:
                chunks.append([day, day])
        return chunks

    # ------------------------------------------------------------------
    # Sincronización
    # ------------------------------------------------------------------
    @api.model
    def _sync_range(self, partner, date_from, date_to, networks=None, deadline=None):
        """Trae solo lo que falta. Devuelve {red: aviso} de lo que no se pudo completar.
        `deadline` (time.monotonic) corta el trabajo; lo pendiente queda para otra vez."""
        partner = partner.sudo()
        notes = {}
        connected = self._connected_networks(partner)
        for network in SYNC_ORDER:
            if network not in connected or (networks is not None and network not in networks):
                continue
            if network == "tiktok":
                try:
                    partner._tiktok_fresh_token(check=True)
                except ValidationError as exc:
                    notes[network] = sanitize_error_message(exc)
                    _logger.warning("Métricas de tiktok, cliente %s: %s", partner.id, notes[network])
                    continue
            rejected = set()
            chunks = self._chunks(self._pending_days(partner, network, date_from, date_to), CHUNK_DAYS[network])
            errors = []
            finished = True
            try:
                for start, end in chunks:
                    if deadline and time.monotonic() > deadline:
                        finished = False
                        break
                    with self.env.cr.savepoint():
                        failure = None
                        try:
                            rows = getattr(self, f"_fetch_{network}_days")(partner, start, end, rejected)
                        except PartialDays as exc:
                            rows, failure = exc.rows, exc
                        self._store_days(partner, network, rows, start, end)
                    if failure:
                        raise failure
            except SYNC_ERRORS as exc:
                errors.append(sanitize_error_message(exc))
            # Las publicaciones van aparte: un día que falla no las bloquea.
            try:
                if finished:
                    with self.env.cr.savepoint():
                        finished = self.env["gl.social.post"]._sync_posts(
                            partner, network, date_from, date_to, deadline)
            except SYNC_ERRORS as exc:
                errors.append(sanitize_error_message(exc))
            if errors:
                _logger.warning("Métricas de %s, cliente %s: %s", network, partner.id, " | ".join(errors))
            if not finished:
                errors.append("Se acabó el tiempo. Lo que falta se completa al volver a tocar Obtener Datos.")
            if errors:
                notes[network] = " | ".join(dict.fromkeys(errors))
        return notes

    @api.model
    def _store_days(self, partner, network, rows, start, end):
        existing = {row.date: row for row in self.sudo().search([
            ("partner_id", "=", partner.id), ("network", "=", network), ("date", ">=", start), ("date", "<=", end),
        ])}
        for day, values in rows.items():
            # Sin ningún dato el día queda como faltante, no como cero.
            if not start <= day <= end or all(v is None for v in values.values()):
                continue
            row = existing.get(day, self.sudo().browse())
            if network in SNAPSHOT_NETWORKS and row and row._has("followers"):
                # La red solo da los de ahora: vale la primera lectura, la más cercana a ese día.
                values = {**values, "followers": None}
            vals = row._metric_vals(DAY_METRICS, values)
            if row:
                row.write(vals)
            else:
                self.sudo().create({"partner_id": partner.id, "network": network, "date": day, **vals})

    @api.model
    def _graph_url(self, path):
        version = self.env["ir.config_parameter"].sudo().get_str("gl_facebook.api_version")
        if not version:
            raise ValidationError("No se configuró la versión del API de Meta/Facebook.")
        return f"https://graph.facebook.com/{version}/{path}"

    def _fetch_facebook_days(self, partner, start, end, rejected):
        # Margen en los bordes: cada valor trae su end_time y lo que sobra se descarta.
        until = min(_meta_ts(end + timedelta(days=2)), int(time.time()))
        url = self._graph_url(f"{partner.facebook_page_id}/insights")
        params = {
            "period": "day", "since": _meta_ts(start - timedelta(days=1)), "until": until,
            "access_token": partner.facebook_page_access_token,
        }

        def meta_day(end_time):
            closed = _utc(end_time).replace(tzinfo=timezone.utc).astimezone(META_TZ)
            return (closed - timedelta(hours=1)).date()

        items = _meta_insights(url, list(FACEBOOK_METRICS), params)
        if not items:
            raise ValidationError("Meta no devolvió métricas de la página.")
        rows = {}
        for item in items:
            metric = FACEBOOK_METRICS.get(item.get("name"))
            for value in item.get("values") or []:
                if metric and isinstance(value.get("value"), (int, float)):
                    rows.setdefault(meta_day(value["end_time"]), {})[metric] = value["value"]
        paid = _facebook_paid_values(_meta_insights(url, ["page_media_view"], {**params, "breakdown": "is_from_ads"}))
        if paid is not None:
            paid = {meta_day(end_time): value for end_time, value in paid.items()}
            for day, values in rows.items():
                if values.get("views") is not None:
                    value = paid.get(day, 0)
                    values["views_paid"] = value if value <= values["views"] else None
        return rows

    def _fetch_instagram_days(self, partner, start, end, rejected):
        token = partner.facebook_page_access_token
        url = self._graph_url(f"{partner.instagram_page_id}/insights")
        days = [end - timedelta(days=i) for i in range((end - start).days + 1)]
        queries = [(url, {
            "period": "day", "metric_type": "total_value", "access_token": token,
            "since": _meta_ts(day), "until": _meta_ts(day + timedelta(days=1)) - 1,
        }) for day in days]
        results = _meta_insights_parallel(queries, list(INSTAGRAM_METRICS), rejected)
        paid = {}
        if not {"views", "views_paid"} & rejected:
            answers = _meta_insights_parallel(
                [(url, {**params, "breakdown": "media_product_type"}) for url, params in queries], ["views"], set())
            paid = {
                day: _instagram_paid_views(items) for day, items in zip(days, answers)
                if not isinstance(items, Exception)}
            if all(value is None for value in paid.values()):
                rejected.add("views_paid")
        rows = {}
        error = None
        for day, items in zip(days, results):
            if isinstance(items, Exception):
                error = error or sanitize_error_message(items)
                continue
            values = {
                INSTAGRAM_METRICS[i["name"]]: _insight_value(i) for i in items if i.get("name") in INSTAGRAM_METRICS}
            if values:
                rows[day] = {**values, "views_paid": paid.get(day)}
            else:
                error = error or "Meta no devolvió métricas de Instagram."
        if end == self._last_closed_day() and end in rows:
            account = _meta_get(self._graph_url(partner.instagram_page_id), {
                "fields": "followers_count", "access_token": token,
            })
            rows[end]["followers"] = account.get("followers_count")
        if error:
            raise PartialDays(error, rows)
        return rows

    def _fetch_tiktok_days(self, partner, start, end, rejected):
        user = self._tiktok_request(partner, "GET", "user/info/", params={"fields": "follower_count"})["user"]
        return {end: {"followers": user.get("follower_count")}}

    def _fetch_linkedin_days(self, partner, start, end, rejected):
        interval = (
            f"&timeIntervals=(timeRange:(start:{_utc_ts(start) * 1000},"
            f"end:{_utc_ts(end + timedelta(days=1)) * 1000}),timeGranularityType:DAY)"
        )
        org = quote(f"urn:li:organization:{partner.id_linkedin_organization}", safe="")
        rows = {}

        def day_values(element):
            return rows.setdefault(_utc(element["timeRange"]["start"] / 1000).date(), {})

        shares = self._linkedin_get(
            f"organizationalEntityShareStatistics?q=organizationalEntity&organizationalEntity={org}{interval}")
        for element in shares.get("elements") or []:
            day_values(element).update(self._linkedin_share_values(element))
        pages = self._linkedin_get(
            f"organizationPageStatistics?q=organization&organization={org}{interval}", optional=True)
        for element in pages.get("elements") or []:
            views = (element.get("totalPageStatistics") or {}).get("views") or {}
            day_values(element)["profile_views"] = (views.get("allPageViews") or {}).get("pageViews")
        followers_url = f"organizationalEntityFollowerStatistics?q=organizationalEntity&organizationalEntity={org}"
        for element in self._linkedin_get(followers_url + interval, optional=True).get("elements") or []:
            gains = element.get("followerGains") or {}
            day_values(element)["followers_gained"] = sum(
                int(gains.get(key) or 0) for key in ("organicFollowerGain", "paidFollowerGain"))
        if end == self._last_closed_day() and end in rows:
            rows[end]["followers"] = self._linkedin_followers(partner)
        return rows

    @api.model
    def _linkedin_followers(self, partner):
        org = quote(f"urn:li:organization:{partner.id_linkedin_organization}", safe="")
        countries = [
            country for element in self._linkedin_get(
                f"organizationalEntityFollowerStatistics?q=organizationalEntity&organizationalEntity={org}",
                optional=True).get("elements") or []
            for country in element.get("followerCountsByGeoCountry") or []
        ]
        return sum(
            int((c.get("followerCounts") or {}).get("organicFollowerCount") or 0) for c in countries
        ) if countries else None

    # ------------------------------------------------------------------
    # Datos que no salen de sumar días
    # ------------------------------------------------------------------
    @api.model
    def _fetch_range_extras(self, partner, network, date_from, date_to):
        """Personas únicas del período y datos de la cuenta a hoy, para el reporte.

        Instagram solo cuenta personas únicas en 30 días como máximo. Un período más largo
        va en `tramos`, sin total: sumarlos contaría varias veces a la misma persona."""
        partner = partner.sudo()
        if network == "tiktok":
            return self._tiktok_request(partner, "GET", "user/info/", params={
                "fields": "video_count,username,display_name,follower_count,following_count,likes_count"})["user"]
        if network == "linkedin":
            return {"followers_count": self._linkedin_followers(partner)}
        if network != "instagram":
            return {}
        token = partner.facebook_page_access_token
        account = _meta_get(self._graph_url(partner.instagram_page_id), {
            "fields": "followers_count,media_count", "access_token": token})
        result = {key: account.get(key) for key in ("followers_count", "media_count")}
        start, last, rejected, ranges = date_from, min(date_to, self._last_closed_day()), set(), []
        while start <= last:
            end = min(last, start + timedelta(days=INSTAGRAM_RANGE_DAYS - 1))
            items = _meta_insights(
                self._graph_url(f"{partner.instagram_page_id}/insights"), list(INSTAGRAM_RANGE_METRICS), {
                    "period": "day", "metric_type": "total_value", "access_token": token,
                    "since": _meta_ts(start), "until": _meta_ts(end + timedelta(days=1)) - 1,
                }, rejected)
            values = {item["name"]: _insight_value(item) for item in items}
            ranges.append({"desde": fields.Date.to_string(start), "hasta": fields.Date.to_string(end), **{
                name: values[name] if isinstance(values.get(name), (int, float)) else None
                for name in INSTAGRAM_RANGE_METRICS}})
            start = end + timedelta(days=1)
        if len(ranges) == 1:
            result.update({name: ranges[0][name] for name in INSTAGRAM_RANGE_METRICS})
        elif ranges:
            result["tramos"] = ranges
            # Los seguidores nuevos no son personas únicas: sí se suman, si no falta ningún tramo.
            follows = [item["follows_and_unfollows"] for item in ranges]
            result["follows_and_unfollows"] = None if None in follows else sum(follows)
        return result

    # ------------------------------------------------------------------
    # TikTok y LinkedIn
    # ------------------------------------------------------------------
    @api.model
    def _tiktok_request(self, partner, method, path, **kwargs):
        response = request_with_retries(
            method, f"https://open.tiktokapis.com/v2/{path}",
            headers={"Authorization": f"Bearer {partner.sudo().tiktok_access_token}"}, timeout=HTTP_TIMEOUT, **kwargs,
        )
        if response.status_code != 200:
            raise ValidationError(f"TikTok: {response_error_message(response)}")
        return response.json()["data"]

    @api.model
    def _linkedin_get(self, path, optional=False, **headers):
        """GET a LinkedIn. Con optional=True, un permiso o recurso que falta deja la métrica sin dato."""
        response = request_with_retries("GET", f"https://api.linkedin.com/rest/{path}", timeout=HTTP_TIMEOUT, headers={
            "Authorization": f"Bearer {self.env['ir.config_parameter'].sudo().get_str('linkedin.access_token')}",
            "LinkedIn-Version": get_linkedin_api_version(self.env),
            "X-RestLi-Protocol-Version": "2.0.0",
            **headers,
        })
        if optional and response.status_code in (400, 403, 404):
            return {}
        if response.status_code != 200:
            raise ValidationError(f"LinkedIn: {response_error_message(response)}")
        return response.json()

    @api.model
    def _linkedin_share_values(self, element):
        stats = element.get("totalShareStatistics") or {}
        values = {
            "views": stats.get("impressionCount"), "reach": stats.get("uniqueImpressionsCount"),
            "clicks": stats.get("clickCount"), "likes": stats.get("likeCount"),
            "comments": stats.get("commentCount"), "shares": stats.get("shareCount"),
        }
        values["interactions"] = sum(int(values[m] or 0) for m in ("clicks", "likes", "comments", "shares"))
        return values

    # ------------------------------------------------------------------
    # Resumen de un rango
    # ------------------------------------------------------------------
    @api.model
    def _range_records(self, partner, network, date_from, date_to):
        """(días, publicaciones) guardados de una red en el rango."""
        domain = [("partner_id", "=", partner.id), ("network", "=", network)]
        return (
            self.sudo().search(domain + [("date", ">=", date_from), ("date", "<=", date_to)], order="date"),
            self.env["gl.social.post"].sudo().search(domain + [
                ("published_at", ">=", datetime.combine(date_from, datetime.min.time())),
                ("published_at", "<", datetime.combine(date_to + timedelta(days=1), datetime.min.time())),
            ]),
        )

    @api.model
    def _followers_at(self, partner, network, day):
        """El registro con los seguidores de esa fecha. Si faltó esa noche, el de pocos días antes; nunca uno posterior."""
        return self.sudo().search([
            ("partner_id", "=", partner.id), ("network", "=", network),
            ("date", "<=", day), ("date", ">=", day - timedelta(days=FOLLOWERS_MARGIN_DAYS)),
        ], order="date desc").filtered(lambda r: r._has("followers"))[:1]

    @api.model
    def _range_followers(self, partner, network, date_from, date_to):
        """{count, date, change}: los de la fecha final y su cambio contra el cierre del período anterior.

        Sin ese cierre se resta el comienzo del período; si tampoco está, no hay cambio. {} si faltan los del final."""
        last = self._followers_at(partner, network, date_to)
        if not last or last.date < date_from:
            return {}
        before = self._followers_at(partner, network, date_from - timedelta(days=1)) or self.sudo().search([
            ("partner_id", "=", partner.id), ("network", "=", network), ("date", ">=", date_from),
            ("date", "<=", date_from + timedelta(days=FOLLOWERS_MARGIN_DAYS)), ("date", "<", last.date),
        ], order="date").filtered(lambda r: r._has("followers"))[:1]
        return {"count": last.followers, "date": last.date,
                "change": last.followers - before.followers if before else None}

    @api.model
    def _range_summary(self, partner, date_from, date_to, networks=None):
        """Resumen por red con lo guardado. El alcance va como promedio y máximo
        diario: sumar personas únicas de varios días daría un número falso."""
        result = {}
        for network, _label in NETWORKS:
            if networks is not None and network not in networks:
                continue
            rows, posts = self._range_records(partner, network, date_from, date_to)
            if not rows and not posts:
                continue
            totals = {}
            partial = []
            asked = rows.filtered(lambda r: r._has_day_data())
            for metric in SUM_METRICS:
                known = asked.filtered(lambda r, metric=metric: r._has(metric))
                if known:
                    totals[metric] = sum(known.mapped(metric))
                    if len(known) < len(asked):
                        partial.append(metric)
            split = rows.filtered(lambda r: r._has("views") and r._has("views_paid"))
            if split:
                totals["views_organic"] = sum(split.mapped("views_organic"))
            reach = [r.reach for r in rows if r._has("reach")]
            if reach:
                totals["reach_daily_average"] = round(sum(reach) / len(reach))
                totals["reach_daily_max"] = max(reach)
            followers = self._range_followers(partner, network, date_from, date_to)
            if followers:
                totals["followers"] = followers["count"]
                if followers["change"] is not None:
                    totals["followers_change"] = followers["change"]
            by_type = {}
            for post in posts:
                stats = by_type.setdefault(post.post_type or "otro", {"posts": 0, "views": 0, "interactions": 0})
                stats["posts"] += 1
                stats["views"] += post.views
                stats["interactions"] += post.interactions
            for metric in ("views", "interactions", "likes", "comments", "shares"):
                known = posts.filtered(lambda p, metric=metric: p._has(metric))
                if known:
                    totals[f"posts_{metric}"] = sum(known.mapped(metric))
            top = posts.sorted(lambda p: (p.views, p.interactions), reverse=True)[:5]
            result[network] = {
                "totals": totals,
                "dias_con_datos": len(asked), "dias_del_periodo": (date_to - date_from).days + 1,
                "metricas_incompletas": partial,
                "publicaciones": len(posts), "por_tipo": by_type,
                "top_posts": [{
                    "fecha": fields.Datetime.to_string(p.published_at), "tipo": p.post_type, "texto": p.message,
                    "url": p.url, **{m: p[m] for m in POST_METRICS if p._has(m)},
                } for p in top],
            }
        return result

    # ------------------------------------------------------------------
    # Tarea nocturna
    # ------------------------------------------------------------------
    @api.model
    def _schedule_social_metrics_cron(self):
        """Programa el histórico a las 22:00 en la zona horaria del administrador."""
        cron = self.env.ref("gl_geniolibre.ir_cron_sync_social_metrics", raise_if_not_found=False)
        if cron:
            cron.sudo().write({
                "name": "GL Histórico de métricas sociales (22:00)",
                "nextcall": self.env["project.marketing"]._paid_refresh_next_call(hour=22),
            })

    @api.model
    def _in_scan_window(self):
        """Si la tarea nocturna puede empezar otro cliente, en hora del administrador."""
        local = datetime.now(self.env["project.marketing"]._paid_refresh_timezone()).time()
        return SCAN_START <= local < SCAN_STOP

    @api.model
    def _snapshot_followers(self, partner):
        """Guarda los seguidores de hoy de las redes que no los dan hacia atrás: noche perdida, dato perdido.
        Una consulta por red. Todo lo demás se puede pedir después, así que no se pide a diario."""
        partner = partner.sudo()
        # De noche, lo que se lee es el cierre de hoy.
        day = datetime.now(self.env["project.marketing"]._paid_refresh_timezone()).date()
        for network in self._connected_networks(partner):
            if network not in SNAPSHOT_NETWORKS:
                continue
            try:
                if network == "tiktok":
                    partner._tiktok_fresh_token()
                with self.env.cr.savepoint():
                    if network == "instagram":
                        followers = _meta_get(self._graph_url(partner.instagram_page_id), {
                            "fields": "followers_count", "access_token": partner.facebook_page_access_token,
                        }).get("followers_count")
                    elif network == "tiktok":
                        followers = self._fetch_tiktok_days(partner, day, day, set())[day]["followers"]
                    else:
                        followers = self._linkedin_followers(partner)
                    self._store_days(partner, network, {day: {"followers": followers}}, day, day)
            except SYNC_ERRORS as exc:
                _logger.warning(
                    "Seguidores de %s, cliente %s: %s", network, partner.id, sanitize_error_message(exc))

    @api.model
    def _cron_sync_social_metrics(self):
        """Cada noche, solo lo que no se puede pedir después: los seguidores de hoy.

        Solo clientes que alguien agregó en Métricas Sociales y no están archivados: tener acceso a sus redes
        no significa que se lleven sus cuentas. Con el mes cerrado (desde el día 4), además completa su
        registro con ese mes, una sola vez. Odoo la llama por turnos de unos dos minutos."""
        if not self._in_scan_window():
            _logger.info("Métricas sociales: fuera de su franja nocturna, no se escanea.")
            return
        tonight = fields.Datetime.now() - timedelta(hours=12)
        partners = self.env["gl.social.reports"].sudo().search([]).partner_id.filtered(
            lambda p: self._connected_networks(p) or self.env["gl.ads.daily"]._connected_platforms(p))
        scans = partners.filtered(
            lambda p: not p.social_metrics_scanned_at or p.social_metrics_scanned_at < tonight
        ).sorted(lambda p: (p.social_metrics_scanned_at or datetime.min, p.id))
        Report = self.env["gl.social.reports"].sudo()
        months = Report._monthly_due(partners, tonight)
        Cron = self.env["ir.cron"]
        remaining = Cron._commit_progress(remaining=len(scans) + len(months))
        jobs = [("scan", partner) for partner in scans] + [("month", partner) for partner in months]
        for index, (kind, partner) in enumerate(jobs):
            if not remaining:
                break
            if not self._in_scan_window():
                # Las demás quedan para mañana. Con 0, Odoo no reintenta ya.
                Cron._commit_progress(remaining=0)
                break
            if kind == "scan":
                self._snapshot_followers(partner)
                partner.social_metrics_scanned_at = fields.Datetime.now()
            else:
                if index and remaining < MONTH_SECONDS:
                    # Un reporte necesita casi un turno entero: abre el próximo.
                    break
                Report._monthly_generate(partner, time.monotonic() + remaining)
            remaining = Cron._commit_progress(1)


class GlSocialPost(models.Model):
    _name = "gl.social.post"
    _inherit = "gl.social.metric.mixin"
    _description = "Publicaciones con métricas"
    _order = "published_at desc, id desc"
    _rec_name = "message"

    external_id = fields.Char("ID en la red", required=True, index=True)
    published_at = fields.Datetime("Publicado", required=True, index=True)
    post_type = fields.Char("Tipo")
    message = fields.Char("Texto")
    url = fields.Char("Enlace")
    image = fields.Image("Imagen", max_width=PICTURE_SIZE[0], max_height=PICTURE_SIZE[1])

    _post_unique = models.Constraint(
        "unique(partner_id, network, external_id)", "Ya existe esa publicación.",
    )

    @api.model
    def _sync_posts(self, partner, network, date_from, date_to, deadline=None):
        """Guarda las publicaciones del rango con su total acumulado hasta hoy.
        Devuelve False si se acabó el tiempo."""
        start = datetime.combine(date_from, datetime.min.time())
        end = datetime.combine(date_to + timedelta(days=1), datetime.min.time())
        domain = [("partner_id", "=", partner.id), ("network", "=", network)]
        existing = {p.external_id: p for p in self.sudo().search(
            domain + [("published_at", ">=", start), ("published_at", "<", end)])}
        # Tras un mes los números casi no cambian: no se vuelven a pedir.
        fresh = fields.Datetime.now() - timedelta(hours=POST_FRESH_HOURS)
        settled = {
            key for key, p in existing.items()
            if p.fetched_at > min(fresh, p.published_at + timedelta(days=POST_SETTLE_DAYS))
        }
        posts = iter(getattr(self, f"_fetch_{network}_posts")(partner, start, end, settled))
        while batch := list(islice(posts, 2 * PARALLEL_REQUESTS)):
            wanted = {
                post["external_id"]: post.get("picture_url") for post in batch
                if post.get("picture_url") and not (
                    post["external_id"] in existing
                    and existing[post["external_id"]].with_context(bin_size=True).image)
            }
            # Los hilos solo hacen HTTP: nunca tocan la base de datos.
            with ThreadPoolExecutor(PARALLEL_REQUESTS) as pool:
                pictures = dict(zip(wanted, pool.map(download_picture, wanted.values())))
            for post in batch:
                row = existing.get(post["external_id"], self.sudo().browse())
                vals = {
                    **row._metric_vals(POST_METRICS, post),
                    "published_at": post["published_at"], "post_type": post.get("post_type"),
                    "message": " ".join((post.get("message") or "").split())[:200] or "Sin texto",
                    "url": post.get("url"),
                }
                if pictures.get(post["external_id"]):
                    vals["image"] = BinaryBytes(pictures[post["external_id"]])
                if row:
                    row.write(vals)
                else:
                    existing[post["external_id"]] = self.sudo().create({
                        "partner_id": partner.id, "network": network, "external_id": post["external_id"], **vals})
            if deadline and time.monotonic() > deadline:
                return False
        return True

    @api.model
    def _meta_pages(self, url, params):
        for _page in range(MAX_PAGES):
            payload = _meta_get(url, params)
            yield payload.get("data") or []
            url, params = (payload.get("paging") or {}).get("next"), None
            if not url:
                return

    def _fetch_facebook_posts(self, partner, start, end, settled):
        page_id = partner.facebook_page_id
        pages = self._meta_pages(self.env["gl.social.daily"]._graph_url(f"{page_id}/feed"), {
            "fields": "id,from,message,created_time,permalink_url,full_picture,shares,attachments{type},"
                      "comments.limit(0).summary(true),insights.metric(post_media_view,"
                      "post_total_media_view_unique,post_reactions_by_type_total)",
            "since": int(start.replace(tzinfo=timezone.utc).timestamp()),
            "until": int(end.replace(tzinfo=timezone.utc).timestamp()) - 1,
            "limit": 50, "access_token": partner.facebook_page_access_token,
        })
        for post in (post for page in pages for post in page):
            author = (post.get("from") or {}).get("id")
            published = _utc(post["created_time"])
            if post["id"] in settled or not start <= published < end or (author and str(author) != str(page_id)):
                continue
            insights = {i.get("name"): _insight_value(i) for i in (post.get("insights") or {}).get("data") or []}
            reactions = insights.get("post_reactions_by_type_total")
            likes = sum(reactions.values()) if isinstance(reactions, dict) else None
            comments = ((post.get("comments") or {}).get("summary") or {}).get("total_count")
            # Meta omite "shares" cuando nadie compartió.
            shares = (post.get("shares") or {}).get("count", 0)
            attachments = (post.get("attachments") or {}).get("data") or [{}]
            yield {
                "external_id": post["id"], "published_at": published,
                "post_type": attachments[0].get("type") or "post", "message": post.get("message"),
                "url": post.get("permalink_url"), "picture_url": post.get("full_picture"), "views": insights.get("post_media_view"),
                "reach": insights.get("post_total_media_view_unique"), "likes": likes, "comments": comments,
                "shares": shares,
                # Sin reacciones conocidas la suma quedaría corta: mejor sin dato.
                "interactions": None if likes is None else likes + (comments or 0) + shares,
            }

    def _fetch_instagram_posts(self, partner, start, end, settled):
        Daily = self.env["gl.social.daily"]
        token = partner.facebook_page_access_token
        pages = self._meta_pages(Daily._graph_url(f"{partner.instagram_page_id}/media"), {
            "fields": "id,media_type,media_product_type,permalink,caption,timestamp,like_count,"
                      "comments_count,media_url,thumbnail_url",
            "since": int(start.replace(tzinfo=timezone.utc).timestamp()),
            "until": int(end.replace(tzinfo=timezone.utc).timestamp()) - 1,
            "limit": 100, "access_token": token,
        })
        rejected = {}
        for page in pages:
            wanted = [
                post for post in page
                if post["id"] not in settled and start <= _utc(post["timestamp"]) < end
            ]
            # Agrupar por tipo: cada uno acepta métricas distintas.
            wanted.sort(key=self._instagram_post_type)
            for i in range(0, len(wanted), 2 * PARALLEL_REQUESTS):
                batch = wanted[i:i + 2 * PARALLEL_REQUESTS]
                for kind in dict.fromkeys(map(self._instagram_post_type, batch)):
                    posts = [post for post in batch if self._instagram_post_type(post) == kind]
                    results = _meta_insights_parallel(
                        [(Daily._graph_url(f"{post['id']}/insights"), {"access_token": token}) for post in posts],
                        list(INSTAGRAM_POST_METRICS), rejected.setdefault(kind, set()))
                    for post, items in zip(posts, results):
                        if isinstance(items, Exception):
                            raise items
                        values = {
                            INSTAGRAM_POST_METRICS[i["name"]]: _insight_value(i)
                            for i in items if i.get("name") in INSTAGRAM_POST_METRICS
                        }
                        yield {
                            "likes": post.get("like_count"), "comments": post.get("comments_count"), **values,
                            "external_id": post["id"], "published_at": _utc(post["timestamp"]), "post_type": kind,
                            "message": post.get("caption"), "url": post.get("permalink"),
                            # En los videos media_url es el MP4.
                            "picture_url": post.get("thumbnail_url") or (
                                None if post.get("media_type") == "VIDEO" else post.get("media_url")),
                        }
            # La lista viene de la más nueva a la más antigua.
            if page and _utc(page[-1]["timestamp"]) < start:
                return

    @api.model
    def _instagram_post_type(self, post):
        return "reel" if post.get("media_product_type") == "REELS" else (post.get("media_type") or "").lower()

    def _fetch_tiktok_posts(self, partner, start, end, settled):
        cursor = int(end.replace(tzinfo=timezone.utc).timestamp()) * 1000
        for _page in range(MAX_PAGES):
            data = self.env["gl.social.daily"]._tiktok_request(
                partner, "POST", "video/list/", json={"max_count": 20, "cursor": cursor},
                params={"fields": "id,title,create_time,share_url,video_description,cover_image_url,"
                                  "like_count,comment_count,share_count,view_count"},
            )
            videos = data.get("videos") or []
            for video in videos:
                published = _utc(video["create_time"])
                if video["id"] in settled or not start <= published < end:
                    continue
                likes, comments, shares = (int(video.get(f"{m}_count") or 0) for m in ("like", "comment", "share"))
                yield {
                    "external_id": video["id"], "published_at": published, "post_type": "video",
                    "message": video.get("video_description") or video.get("title"), "url": video.get("share_url"),
                    "picture_url": video.get("cover_image_url"),
                    "views": video.get("view_count"), "likes": likes, "comments": comments, "shares": shares,
                    "interactions": likes + comments + shares,
                }
            if not data.get("has_more") or not videos or _utc(videos[-1]["create_time"]) < start:
                return
            cursor = data["cursor"]

    def _fetch_linkedin_posts(self, partner, start, end, settled):
        Daily = self.env["gl.social.daily"]
        org = quote(f"urn:li:organization:{partner.id_linkedin_organization}", safe="")
        posts = {}
        for page in range(MAX_PAGES):
            elements = Daily._linkedin_get(
                f"posts?q=author&author={org}&count=100&start={page * 100}&sortBy=LAST_MODIFIED",
                **{"X-RestLi-Method": "FINDER"},
            ).get("elements") or []
            for post in elements:
                published = post.get("publishedAt") and _utc(post["publishedAt"] / 1000)
                if (published and start <= published < end and post["id"] not in settled
                        and post.get("lifecycleState") == "PUBLISHED"):
                    posts[post["id"]] = {
                        "external_id": post["id"], "published_at": published,
                        "post_type": _linkedin_post_type(post), "image_urn": _linkedin_image_urn(post),
                        "message": post.get("commentary")
                        or ((post.get("content") or {}).get("article") or {}).get("title"),
                        "url": f"https://www.linkedin.com/feed/update/{post['id']}",
                    }
            if len(elements) < 100:
                break
        images = list(dict.fromkeys(post["image_urn"] for post in posts.values() if post["image_urn"]))
        for i in range(0, len(images), 20):
            found = Daily._linkedin_get(
                f"images?ids=List({','.join(quote(urn, safe='') for urn in images[i:i + 20])})", optional=True)
            for post in posts.values():
                image = (found.get("results") or {}).get(post["image_urn"]) or {}
                post["picture_url"] = image.get("downloadUrl") or post.get("picture_url")
        for kind, param in (("share", "shares"), ("ugcPost", "ugcPosts")):
            urns = [urn for urn in posts if f":{kind}:" in urn]
            for i in range(0, len(urns), 20):
                stats = Daily._linkedin_get(
                    f"organizationalEntityShareStatistics?q=organizationalEntity&organizationalEntity={org}"
                    f"&{param}=List({','.join(quote(urn, safe='') for urn in urns[i:i + 20])})")
                for element in stats.get("elements") or []:
                    if element.get(kind) in posts:
                        posts[element[kind]].update(Daily._linkedin_share_values(element))
        return posts.values()
