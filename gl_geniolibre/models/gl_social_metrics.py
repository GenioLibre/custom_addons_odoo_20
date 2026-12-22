# -*- coding: utf-8 -*-
"""Histórico propio de métricas sociales: una fila por cliente, red y día, y otra
por publicación. Al pedir un rango solo se consultan los días que faltan."""
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

from odoo import api, fields, models
from odoo.exceptions import ValidationError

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
POST_SETTLE_DAYS = 30
# Una publicación recién consultada no se repite: así un corte por tiempo avanza al reintentar.
POST_FRESH_HOURS = 6
HTTP_TIMEOUT = 30
MAX_PAGES = 50
PARALLEL_REQUESTS = 5
# Instagram va al final: hace muchas consultas y dejaría sin tiempo a las demás.
SYNC_ORDER = ("facebook", "linkedin", "tiktok", "instagram")
SYNC_ERRORS = (ValidationError, requests.exceptions.RequestException, ValueError, TypeError, KeyError, AttributeError)

SUM_METRICS = (
    "followers_gained", "views", "profile_views", "interactions", "likes", "comments", "shares", "saves", "clicks",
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

    _day_unique = models.Constraint(
        "unique(partner_id, network, date)", "Ya existe ese día para el cliente y la red.",
    )

    # ------------------------------------------------------------------
    # Qué falta
    # ------------------------------------------------------------------
    @api.model
    def _last_closed_day(self):
        """Último día ya terminado en todas las redes (incluido el Pacífico)."""
        return (fields.Datetime.now() - timedelta(hours=10)).date() - timedelta(days=1)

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
        done = {r.date for r in rows if r.fetched_at.date() > r.date + timedelta(days=SETTLE_DAYS)}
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
            if network not in connected or (networks and network not in networks):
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
                errors.append("Se acabó el tiempo. Lo que falta se completa esta noche o al volver a generar.")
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
        items = _meta_insights(self._graph_url(f"{partner.facebook_page_id}/insights"), list(FACEBOOK_METRICS), {
            "period": "day", "since": _meta_ts(start - timedelta(days=1)), "until": until,
            "access_token": partner.facebook_page_access_token,
        })
        if not items:
            raise ValidationError("Meta no devolvió métricas de la página.")
        rows = {}
        for item in items:
            metric = FACEBOOK_METRICS.get(item.get("name"))
            for value in item.get("values") or []:
                if metric and isinstance(value.get("value"), (int, float)):
                    closed = _utc(value["end_time"]).replace(tzinfo=timezone.utc).astimezone(META_TZ)
                    rows.setdefault((closed - timedelta(hours=1)).date(), {})[metric] = value["value"]
        return rows

    def _fetch_instagram_days(self, partner, start, end, rejected):
        token = partner.facebook_page_access_token
        url = self._graph_url(f"{partner.instagram_page_id}/insights")
        days = [end - timedelta(days=i) for i in range((end - start).days + 1)]
        results = _meta_insights_parallel([(url, {
            "period": "day", "metric_type": "total_value", "access_token": token,
            "since": _meta_ts(day), "until": _meta_ts(day + timedelta(days=1)) - 1,
        }) for day in days], list(INSTAGRAM_METRICS), rejected)
        rows = {}
        error = None
        for day, items in zip(days, results):
            if isinstance(items, Exception):
                error = error or sanitize_error_message(items)
                continue
            values = {
                INSTAGRAM_METRICS[i["name"]]: _insight_value(i) for i in items if i.get("name") in INSTAGRAM_METRICS}
            if values:
                rows[day] = values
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
            countries = [
                country for element in self._linkedin_get(followers_url, optional=True).get("elements") or []
                for country in element.get("followerCountsByGeoCountry") or []
            ]
            if countries:
                rows[end]["followers"] = sum(
                    int((c.get("followerCounts") or {}).get("organicFollowerCount") or 0) for c in countries)
        return rows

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
    def _range_summary(self, partner, date_from, date_to):
        """Resumen por red con lo guardado. El alcance va como promedio y máximo
        diario: sumar personas únicas de varios días daría un número falso."""
        result = {}
        Post = self.env["gl.social.post"].sudo()
        for network, _label in NETWORKS:
            domain = [("partner_id", "=", partner.id), ("network", "=", network)]
            rows = self.sudo().search(
                domain + [("date", ">=", date_from), ("date", "<=", date_to)], order="date")
            posts = Post.search(domain + [
                ("published_at", ">=", datetime.combine(date_from, datetime.min.time())),
                ("published_at", "<", datetime.combine(date_to + timedelta(days=1), datetime.min.time())),
            ])
            if not rows and not posts:
                continue
            totals = {}
            partial = []
            for metric in SUM_METRICS:
                known = rows.filtered(lambda r, metric=metric: r._has(metric))
                if known:
                    totals[metric] = sum(known.mapped(metric))
                    if len(known) < len(rows):
                        partial.append(metric)
            reach = [r.reach for r in rows if r._has("reach")]
            if reach:
                totals["reach_daily_average"] = round(sum(reach) / len(reach))
                totals["reach_daily_max"] = max(reach)
            followers = [r.followers for r in rows if r._has("followers")]
            if followers:
                totals["followers"] = followers[-1]
                if len(followers) > 1:
                    totals["followers_change"] = followers[-1] - followers[0]
            by_type = {}
            for post in posts:
                stats = by_type.setdefault(post.post_type or "otro", {"posts": 0, "views": 0, "interactions": 0})
                stats["posts"] += 1
                stats["views"] += post.views
                stats["interactions"] += post.interactions
            if posts:
                for metric in ("views", "interactions"):
                    totals[f"posts_{metric}"] = sum(posts.mapped(metric))
            top = posts.sorted(lambda p: (p.views, p.interactions), reverse=True)[:5]
            result[network] = {
                "totals": totals,
                "dias_con_datos": len(rows), "dias_del_periodo": (date_to - date_from).days + 1,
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
    def _cron_sync_social_metrics(self):
        """Cada noche completa los últimos 90 días de los clientes con proyecto de
        marketing activo. La primera vez trae el histórico; después, solo lo nuevo."""
        partners = self.env["project.project"].sudo().search([
            ("project_type", "=", "marketing"), ("partner_id", "!=", False),
        ]).partner_id.filtered(self._connected_networks)
        Cron = self.env["ir.cron"]
        remaining = Cron._commit_progress(remaining=len(partners))
        last = self._last_closed_day()
        for partner in partners:
            if not remaining:
                break
            self._sync_range(partner, last - timedelta(days=89), last, deadline=time.monotonic() + remaining)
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
        for post in getattr(self, f"_fetch_{network}_posts")(partner, start, end, settled):
            row = existing.get(post["external_id"], self.sudo().browse())
            vals = {
                **row._metric_vals(POST_METRICS, post),
                "published_at": post["published_at"], "post_type": post.get("post_type"),
                "message": " ".join((post.get("message") or "").split())[:200] or "Sin texto", "url": post.get("url"),
            }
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
            "fields": "id,from,message,created_time,permalink_url,shares,attachments{type},"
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
                "url": post.get("permalink_url"), "views": insights.get("post_media_view"),
                "reach": insights.get("post_total_media_view_unique"), "likes": likes, "comments": comments,
                "shares": shares,
                # Sin reacciones conocidas la suma quedaría corta: mejor sin dato.
                "interactions": None if likes is None else likes + (comments or 0) + shares,
            }

    def _fetch_instagram_posts(self, partner, start, end, settled):
        Daily = self.env["gl.social.daily"]
        token = partner.facebook_page_access_token
        pages = self._meta_pages(Daily._graph_url(f"{partner.instagram_page_id}/media"), {
            "fields": "id,media_type,media_product_type,permalink,caption,timestamp,like_count,comments_count",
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
                params={"fields": "id,title,create_time,share_url,video_description,"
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
                        "external_id": post["id"], "published_at": published, "post_type": "post",
                        "message": post.get("commentary"),
                        "url": f"https://www.linkedin.com/feed/update/{post['id']}",
                    }
            if len(elements) < 100:
                break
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
