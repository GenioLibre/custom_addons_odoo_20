# -*- coding: utf-8 -*-
"""Histórico de anuncios: una fila por día y conjunto (Meta Ads) o por día,
campaña y palabra clave (Google Ads). Cada cliente tiene su cuenta publicitaria,
así que se toma la cuenta entera, también las campañas ya terminadas."""
import json
import logging
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from google.ads.googleads.errors import GoogleAdsException
from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.binary import BinaryBytes

from ..services.social_http import sanitize_error_message
from .gl_social_metrics import PARALLEL_REQUESTS, SYNC_ERRORS, _meta_get, download_picture
from .project_marketing import _get_meta_marketing_access_token, _meta_error_text, _meta_request_all

_logger = logging.getLogger(__name__)

PLATFORMS = [("meta_ads", "Meta Ads"), ("google_ads", "Google Ads")]
ADS_HISTORY_DAYS = 1095
ADS_CHUNK_DAYS = 30
# Las conversiones llegan tarde: los últimos días se vuelven a pedir.
ADS_SETTLE_DAYS = 7
ADSET_REFRESH_DAYS = 7
GOOGLE_TIMEOUT = 60
ADS_ERRORS = (*SYNC_ERRORS, GoogleAdsException, GoogleAPIError, GoogleAuthError)
# Sin este filtro Meta omite lo archivado y borrado, aunque haya gastado.
META_STATUSES = {
    "campaign": ["ACTIVE", "PAUSED", "DELETED", "ARCHIVED", "IN_PROCESS", "WITH_ISSUES"],
    "adset": ["ACTIVE", "PAUSED", "DELETED", "ARCHIVED", "CAMPAIGN_PAUSED", "IN_PROCESS", "WITH_ISSUES"],
}
ADS_SUMS = ("spend", "impressions", "clicks", "interactions", "conversions", "all_conversions")


def ads_error_text(exc):
    if isinstance(exc, GoogleAdsException):
        exc = "; ".join(error.message for error in exc.failure.errors) or "error sin detalle"
    return sanitize_error_message(exc)


def _ratio(value, total, factor=1, digits=2):
    return round(value / total * factor, digits) if total else 0.0


class GlAdsDaily(models.Model):
    _name = "gl.ads.daily"
    _description = "Métricas de anuncios por día"
    _order = "date desc, partner_id, platform, level, spend desc"

    partner_id = fields.Many2one("res.partner", string="Cliente", required=True, index=True, ondelete="cascade")
    platform = fields.Selection(PLATFORMS, string="Plataforma", required=True, index=True)
    account_id = fields.Char("Cuenta publicitaria", required=True)
    # La fila "account" es el total del día y marca que ese día ya se consultó.
    level = fields.Selection([
        ("account", "Total del día"), ("campaign", "Campaña"), ("adset", "Conjunto"), ("keyword", "Palabra clave"),
    ], string="Nivel", required=True, index=True)
    date = fields.Date("Día", required=True, index=True)
    external_id = fields.Char("ID en la plataforma", required=True)
    name = fields.Char("Nombre")
    campaign_external_id = fields.Char("ID de campaña")
    campaign_name = fields.Char("Campaña")
    currency = fields.Char("Moneda")
    spend = fields.Float("Gasto", digits=(16, 2))
    impressions = fields.Integer("Impresiones")
    clicks = fields.Integer("Clics")
    interactions = fields.Integer("Interacciones")
    conversions = fields.Float("Conversiones")
    all_conversions = fields.Float("Todas las conversiones")
    actions_json = fields.Text("Acciones (técnico)")
    fetched_at = fields.Datetime("Consultado", required=True, default=fields.Datetime.now)

    _ads_day_unique = models.Constraint(
        "unique(partner_id, platform, account_id, level, external_id, date)", "Ya existe esa métrica del día.",
    )

    # ------------------------------------------------------------------
    # Sincronización
    # ------------------------------------------------------------------
    @api.model
    def _ads_account(self, partner, platform):
        partner = partner.sudo()
        account = partner.id_facebook_ad_account if platform == "meta_ads" else partner.id_google_ads_account
        return (account or "").removeprefix("act_").replace("-", "").strip()

    @api.model
    def _connected_platforms(self, partner):
        return [platform for platform, _label in PLATFORMS if self._ads_account(partner, platform)]

    @api.model
    def _ads_domain(self, partner, platform, date_from, date_to):
        return [
            ("partner_id", "=", partner.id), ("platform", "=", platform),
            ("account_id", "=", self._ads_account(partner, platform)),
            ("date", ">=", date_from), ("date", "<=", date_to),
        ]

    @api.model
    def _ads_pending_days(self, partner, platform, date_from, date_to):
        closed_day = self.env["gl.social.daily"]._last_closed_day
        last = closed_day()
        date_from, date_to = max(date_from, last - timedelta(days=ADS_HISTORY_DAYS - 1)), min(date_to, last)
        rows = self.sudo().search(
            self._ads_domain(partner, platform, date_from, date_to) + [("level", "=", "account")])
        done = {r.date for r in rows if closed_day(r.fetched_at) >= r.date + timedelta(days=ADS_SETTLE_DAYS)}
        days = (date_from + timedelta(days=i) for i in range((date_to - date_from).days + 1))
        return [day for day in days if day not in done]

    @api.model
    def _sync_ads(self, partner, date_from, date_to, platforms=None, deadline=None):
        """Trae solo los días que faltan. Devuelve {plataforma: aviso}."""
        partner = partner.sudo()
        notes = {}
        for platform in self._connected_platforms(partner):
            if platforms is not None and platform not in platforms:
                continue
            pending = self._ads_pending_days(partner, platform, date_from, date_to)
            try:
                for start, end in self.env["gl.social.daily"]._chunks(pending, ADS_CHUNK_DAYS):
                    if deadline and time.monotonic() > deadline:
                        notes[platform] = "Se acabó el tiempo. Lo que falta se completa al volver a tocar Obtener Datos."
                        break
                    with self.env.cr.savepoint():
                        self._store_ads(partner, platform, start, end,
                                        getattr(self, f"_fetch_{platform}_days")(partner, start, end))
            except ADS_ERRORS as exc:
                notes[platform] = ads_error_text(exc)
                _logger.warning("Anuncios de %s, cliente %s: %s", platform, partner.id, notes[platform])
        return notes

    @api.model
    def _store_ads(self, partner, platform, start, end, rows):
        account = self._ads_account(partner, platform)
        currency = next((row["currency"] for row in rows if row.get("currency")), False)
        days = {start + timedelta(days=i): dict.fromkeys(ADS_SUMS, 0) for i in range((end - start).days + 1)}
        for row in rows:
            # Las palabras clave ya están dentro de su campaña.
            if row["level"] != "keyword":
                for metric in ADS_SUMS:
                    days[row["date"]][metric] += row.get(metric) or 0
        rows = rows + [{
            "level": "account", "date": day, "external_id": account, "name": "Total del día",
            "currency": currency, **totals,
        } for day, totals in days.items()]
        self.sudo().search(self._ads_domain(partner, platform, start, end)).unlink()
        self.sudo().create([
            {"partner_id": partner.id, "platform": platform, "account_id": account, **row} for row in rows])

    @api.model
    def _meta_ads_insights(self, partner, level, start, end, metrics, **params):
        """Insights de la cuenta por nivel, incluidas campañas archivadas o borradas."""
        account = self._ads_account(partner, "meta_ads")
        url = self.env["gl.social.daily"]._graph_url(f"act_{account}/insights")
        params = {
            "access_token": _get_meta_marketing_access_token(self.env), "level": level, "limit": 500,
            "time_range": json.dumps({"since": str(start), "until": str(end)}), "fields": metrics, **params,
        }
        statuses = META_STATUSES.get(level)
        if statuses:
            filtering = json.dumps([{"field": f"{level}.effective_status", "operator": "IN", "value": statuses}])
            status, payload = _meta_request_all(url, params={**params, "filtering": filtering}, timeout=GOOGLE_TIMEOUT)
            if status == 200:
                return payload["data"]
            if (payload.get("error") or {}).get("code") != 100:
                raise ValidationError(f"Meta Ads: {_meta_error_text(payload)}")
            _logger.warning("Meta rechazó el filtro de estados: no saldrán anuncios borrados (%s)", level)
        status, payload = _meta_request_all(url, params=params, timeout=GOOGLE_TIMEOUT)
        if status != 200:
            raise ValidationError(f"Meta Ads: {_meta_error_text(payload)}")
        return payload["data"]

    def _fetch_meta_ads_days(self, partner, start, end):
        items = self._meta_ads_insights(
            partner, "adset", start, end,
            "adset_id,adset_name,campaign_id,campaign_name,account_currency,spend,impressions,clicks,actions",
            time_increment=1)
        return [{
            "level": "adset", "date": fields.Date.to_date(item["date_start"]), "external_id": item["adset_id"],
            "name": item.get("adset_name"), "campaign_external_id": item.get("campaign_id"),
            "campaign_name": item.get("campaign_name"), "currency": item.get("account_currency"),
            "spend": float(item.get("spend") or 0), "impressions": int(item.get("impressions") or 0),
            "clicks": int(item.get("clicks") or 0),
            "actions_json": json.dumps({
                action["action_type"]: float(action.get("value") or 0) for action in item.get("actions") or []}),
        } for item in items]

    @api.model
    def _google_search(self, partner, query):
        service = partner.sudo()._get_google_ads_client().get_service("GoogleAdsService")
        return service.search(
            customer_id=self._ads_account(partner, "google_ads"), query=query, timeout=GOOGLE_TIMEOUT)

    def _fetch_google_ads_days(self, partner, start, end):
        metrics = ("metrics.impressions, metrics.clicks, metrics.cost_micros, metrics.interactions, "
                   "metrics.conversions, metrics.all_conversions")
        period = f"segments.date BETWEEN '{start}' AND '{end}'"

        def values(row):
            return {
                "date": fields.Date.to_date(row.segments.date), "currency": row.customer.currency_code,
                "campaign_external_id": str(row.campaign.id), "campaign_name": row.campaign.name,
                "impressions": int(row.metrics.impressions or 0), "clicks": int(row.metrics.clicks or 0),
                "spend": float(row.metrics.cost_micros or 0) / 1_000_000,
                "interactions": int(row.metrics.interactions or 0),
                "conversions": float(row.metrics.conversions or 0),
                "all_conversions": float(row.metrics.all_conversions or 0),
            }

        rows = [{
            "level": "campaign", "external_id": str(row.campaign.id), "name": row.campaign.name, **values(row),
        } for row in self._google_search(partner, f"""
            SELECT segments.date, customer.currency_code, campaign.id, campaign.name, {metrics}
            FROM campaign WHERE {period}""")]
        rows += [{
            "level": "keyword", "name": row.ad_group_criterion.keyword.text,
            "external_id": f"{row.ad_group.id}~{row.ad_group_criterion.criterion_id}", **values(row),
        } for row in self._google_search(partner, f"""
            SELECT segments.date, customer.currency_code, campaign.id, campaign.name, ad_group.id,
                   ad_group_criterion.criterion_id, ad_group_criterion.keyword.text, {metrics}
            FROM keyword_view WHERE {period} AND metrics.impressions > 0""")]
        return [row for row in rows if any(row[metric] for metric in ADS_SUMS)]

    # ------------------------------------------------------------------
    # Personas únicas del período: no se pueden sumar por día
    # ------------------------------------------------------------------
    @api.model
    def _fetch_meta_ads_reach(self, partner, date_from, date_to):
        """{(nivel, id): {reach, frequency}} de todo el período."""
        result = {}
        for level, key in (("account", None), ("campaign", "campaign_id"), ("adset", "adset_id")):
            metrics = ",".join(filter(None, (key, "reach,frequency")))
            for item in self._meta_ads_insights(partner, level, date_from, date_to, metrics):
                result[level, item[key] if key else None] = {
                    "reach": int(item.get("reach") or 0), "frequency": round(float(item.get("frequency") or 0), 2)}
        return result

    # ------------------------------------------------------------------
    # Datos para el reporte
    # ------------------------------------------------------------------
    @api.model
    def _group_rows(self, rows, key):
        """Suma los días por campaña, conjunto o texto. El nombre es el más reciente."""
        groups = {}
        for row in rows.sorted("date"):
            group = groups.setdefault(key(row), {**dict.fromkeys(ADS_SUMS, 0), "actions": defaultdict(float)})
            for metric in ADS_SUMS:
                group[metric] += row[metric]
            for action, value in json.loads(row.actions_json or "{}").items():
                group["actions"][action] += value
            group.update(name=row.name, campaign_id=row.campaign_external_id, campaign_name=row.campaign_name)
        return groups

    @api.model
    def _meta_ads_report(self, partner, date_from, date_to, reach):
        rows = self.sudo().search(
            self._ads_domain(partner, "meta_ads", date_from, date_to) + [("level", "=", "adset")])
        if not rows:
            return {}

        def record(group, level, external_id, **extra):
            unique = reach.get((level, external_id)) or {}
            people = unique.get("reach")
            return {
                **extra, "impressions": group["impressions"], "clicks": group["clicks"],
                "spend": round(group["spend"], 2), "reach": people, "frequency": unique.get("frequency"),
                "ctr": _ratio(group["clicks"], group["impressions"], 100),
                "cpc": _ratio(group["spend"], group["clicks"]),
                "cpm": _ratio(group["spend"], group["impressions"], 1000),
                "cpp": None if people is None else _ratio(group["spend"], people),
                "actions": {k: int(v) if v == int(v) else round(v, 2) for k, v in group["actions"].items()},
            }

        def records(groups, build):
            shown = [(k, g) for k, g in groups.items() if g["impressions"] or g["clicks"]]
            return [build(k, g) for k, g in sorted(shown, key=lambda item: -item[1]["spend"])]

        campaigns = records(self._group_rows(rows, lambda r: r.campaign_external_id), lambda k, g: record(
            g, "campaign", k, campaign_id=k, name=g["campaign_name"]))
        adsets = records(self._group_rows(rows, lambda r: r.external_id), lambda k, g: record(
            g, "adset", k, adset_id=k, name=g["name"], campaign_id=g["campaign_id"],
            campaign_name=g["campaign_name"]))
        if not campaigns:
            return {}
        total = record(self._group_rows(rows, lambda r: "")[""], "account", None)
        chats = total.pop("actions").get("onsite_conversion.messaging_conversation_started_7d", 0)
        return {
            "summary": {
                **total, "total_campaigns": len(campaigns), "total_conversaciones": chats,
                "account_currency": next((r.currency for r in rows if r.currency), ""),
            },
            "campaigns": campaigns, "adsets": adsets,
        }

    @api.model
    def _google_ads_report(self, partner, date_from, date_to):
        rows = self.sudo().search(
            self._ads_domain(partner, "google_ads", date_from, date_to) + [("level", "in", ("campaign", "keyword"))])
        campaign_rows = rows.filtered(lambda r: r.level == "campaign")
        if not campaign_rows:
            return {}
        campaigns = [{
            "id": key, "name": group["name"], "impressions": group["impressions"], "clicks": group["clicks"],
            "cost": round(group["spend"], 2),
            # El PDF multiplica estas dos por 100.
            "ctr": _ratio(group["clicks"], group["impressions"], digits=4),
            "interaction_rate": _ratio(group["interactions"], group["impressions"], digits=4),
            "average_cpc": _ratio(group["spend"], group["clicks"]),
            "conversion_rate": _ratio(group["conversions"], group["interactions"], 100),
            "all_conversions": round(group["all_conversions"], 2),
            "cost_per_all_conversions": _ratio(group["spend"], group["all_conversions"]),
        } for key, group in self._group_rows(campaign_rows, lambda r: r.external_id).items()]
        keywords = [{
            "keyword": key, "clicks": group["clicks"], "impressions": group["impressions"],
            "conversions": round(group["conversions"], 2), "cost": round(group["spend"], 2),
            "cost_per_conversion": _ratio(group["spend"], group["conversions"]),
            "average_cpc": _ratio(group["spend"], group["clicks"]),
        } for key, group in self._group_rows(rows - campaign_rows, lambda r: r.name).items()]
        total = self._group_rows(campaign_rows, lambda r: "")[""]
        return {
            "summary": {
                "total_campaigns": len(campaigns),
                "account_currency": next((r.currency for r in campaign_rows if r.currency), ""),
                "impressions": total["impressions"], "clicks": total["clicks"], "spend": round(total["spend"], 2),
                "ctr": _ratio(total["clicks"], total["impressions"], 100),
                "cpc": _ratio(total["spend"], total["clicks"]),
                "conversions": round(total["all_conversions"], 2),
                "cost_per_conversion": _ratio(total["spend"], total["all_conversions"]),
            },
            "campaigns": sorted(campaigns, key=lambda c: -c["cost"]),
            "keywords_summary": sorted(keywords, key=lambda k: -k["clicks"])[:10],
        }


class GlAdsAdset(models.Model):
    _name = "gl.ads.adset"
    _description = "Vista previa de conjuntos de anuncios"

    external_id = fields.Char("ID en Meta", required=True)
    ad_names = fields.Text("Anuncios")
    image = fields.Image("Imagen", max_width=480, max_height=480)
    fetched_at = fields.Datetime("Consultado", required=True)

    _adset_unique = models.Constraint("unique(external_id)", "Ya existe ese conjunto.")

    @api.model
    def _refresh(self, external_ids, deadline=None):
        """Guarda nombres e imagen del primer anuncio. Si algo falla, el reporte sale sin vista previa."""
        limit = fields.Datetime.now() - timedelta(days=ADSET_REFRESH_DAYS)
        known = {a.external_id: a for a in self.sudo().search([("external_id", "in", external_ids)])}
        wanted = [i for i in external_ids if i not in known or known[i].fetched_at < limit]
        if not wanted:
            return
        token = _get_meta_marketing_access_token(self.env)
        base_url = self.env["gl.social.daily"]._graph_url("")

        def fetch(external_id):
            try:
                ads = _meta_get(f"{base_url}{external_id}/ads", {
                    "access_token": token, "limit": 50,
                    "fields": "name,creative{thumbnail_url,image_url,object_story_spec,asset_feed_spec,"
                              "effective_object_story_id}",
                }).get("data") or []
                url = self._creative_picture(base_url, token, ads[0].get("creative") or {}) if ads else None
                return ads, download_picture(url)
            except SYNC_ERRORS as exc:
                _logger.info("Sin vista previa del conjunto %s: %s", external_id, sanitize_error_message(exc))
                return None

        for i in range(0, len(wanted), PARALLEL_REQUESTS):
            if deadline and time.monotonic() > deadline:
                return
            batch = wanted[i:i + PARALLEL_REQUESTS]
            # Los hilos solo hacen HTTP: nunca tocan la base de datos.
            with ThreadPoolExecutor(PARALLEL_REQUESTS) as pool:
                results = list(pool.map(fetch, batch))
            for external_id, result in zip(batch, results):
                if result is None:
                    continue
                ads, picture = result
                names = [" ".join((ad.get("name") or "").split()) for ad in ads]
                vals = {
                    "ad_names": "\n".join(name for name in names if name), "fetched_at": fields.Datetime.now(),
                    **({"image": BinaryBytes(picture)} if picture else {}),
                }
                if external_id in known:
                    known[external_id].write(vals)
                else:
                    self.sudo().create({"external_id": external_id, **vals})

    @api.model
    def _creative_picture(self, base_url, token, creative):
        for image in (creative.get("asset_feed_spec") or {}).get("images") or []:
            if image.get("url"):
                return image["url"]
        spec = creative.get("object_story_spec") or {}
        for block in (spec.get(key) or {} for key in ("link_data", "photo_data", "video_data", "template_data")):
            url = block.get("picture") or block.get("image_url") or block.get("thumbnail_url")
            if url:
                return url
        if creative.get("effective_object_story_id"):
            try:
                story = _meta_get(f"{base_url}{creative['effective_object_story_id']}", {
                    "access_token": token, "fields": "full_picture"})
                if story.get("full_picture"):
                    return story["full_picture"]
            except SYNC_ERRORS:
                pass
        return creative.get("image_url") or creative.get("thumbnail_url")
