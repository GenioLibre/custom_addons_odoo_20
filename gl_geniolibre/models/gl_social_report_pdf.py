# -*- coding: utf-8 -*-
"""Reporte de Marketing desde Métricas Sociales: el mismo PDF que se generaba en el
proyecto, armado con los datos guardados. Cada resumen guarda su propia copia."""
import base64
import json

from odoo import fields, models, _
from odoo.exceptions import ValidationError

from ..services.report_text import report_text
from .gl_social_metrics import NETWORKS

TOP_POSTS = 5
# Largo del texto de una publicación en el PDF.
COPY_LENGTH = 100


def _value(record, metric):
    return record[metric] if record._has(metric) else None


def _by_type(posts, metrics, key=lambda post: post.post_type or "post"):
    """{tipo: {posts, ...}} sumando `metrics` = {nombre en el PDF: métrica guardada}."""
    result = {}
    for post in posts:
        stats = result.setdefault(key(post), {"posts": 0, **dict.fromkeys(metrics, 0)})
        stats["posts"] += 1
        for name, metric in metrics.items():
            stats[name] += post[metric]
    return result


class GlSocialReportPdf(models.Model):
    _inherit = "gl.social.reports"

    def _report_payload(self, networks, platforms, extras, period):
        """Datos del PDF. None significa "sin dato": se imprime una raya, no un cero."""
        self.ensure_one()
        Ads = self.env["gl.ads.daily"]
        start, end = period["start"], period["end"]
        meta_reach = {(level, key): value for level, key, value in extras.get("meta_ads") or []}
        payload = {
            "partner_id": self.partner_id.id, "partner_name": self.partner_id.name,
            "report_period": {
                "since": fields.Date.to_string(start), "until": fields.Date.to_string(end)},
            **{f"{network}_data": {} for network, _label in NETWORKS}, "meta_ads_data": {}, "google_ads_data": {},
        }
        for network in networks:
            days, posts = self.env["gl.social.daily"]._range_records(
                self.partner_id, network, start, end)
            extra = extras.get(network) or {}
            if days or posts or extra:
                payload[f"{network}_data"] = getattr(self, f"_payload_{network}")(days, posts, extra, start)
        if "meta_ads" in platforms:
            payload["meta_ads_data"] = Ads._meta_ads_report(
                self.partner_id, start, end, meta_reach)
        if "google_ads" in platforms:
            payload["google_ads_data"] = Ads._google_ads_report(self.partner_id, start, end)
        return payload

    def _sum_days(self, days, metric):
        known = days.filtered(lambda day: day._has(metric))
        return sum(known.mapped(metric)) if known else None

    def _views_split(self, days):
        split = days.filtered(lambda day: day._has("views") and day._has("views_paid"))
        # Con días sin separar, la suma no cuadraría con el total.
        if not split or len(split) < len(days.filtered(lambda day: day._has("views"))):
            return {}
        return {"views_organic": sum(split.mapped("views_organic")), "views_paid": sum(split.mapped("views_paid"))}

    def _payload_facebook(self, days, posts, extra, start):
        followers = days.filtered(lambda day: day._has("followers")).sorted("date").mapped("followers")
        views, engagements = self._sum_days(days, "views"), self._sum_days(days, "interactions")
        return {
            "totals": {
                "page_media_view": views, "page_views_total": self._sum_days(days, "profile_views"),
                "page_post_engagements": engagements, "page_follows": followers[-1] if followers else None,
                "followers_diff": self.env["gl.social.daily"]._followers_change(
                    self.partner_id, "facebook", days, start),
                "engagement_rate": round((engagements or 0) / views * 100, 2) if views else 0.0,
                **self._views_split(days),
            },
            "post_type_summary": _by_type(posts, {
                "views": "views", "reactions": "likes", "comments": "comments", "shares": "shares"}),
            "top_posts": [{
                "post_row_id": post.id, "type": post.post_type or "post", "message": (post.message or "")[:100],
                "views": _value(post, "views"), "reactions": _value(post, "likes"),
                "comments": _value(post, "comments"), "shares": _value(post, "shares"), "permalink": post.url,
            } for post in posts.sorted("views", reverse=True)[:TOP_POSTS]],
        }

    def _payload_instagram(self, days, posts, extra, start):
        followers = days.filtered(lambda day: day._has("followers")).sorted("date").mapped("followers")
        reach = [day.reach for day in days if day._has("reach")]
        summary = _by_type(posts, {
            "views": "views", "total_interactions": "interactions",
        }, lambda post: (post.post_type or "").upper())
        for kind, stats in summary.items():
            # El alcance son personas: sumar publicaciones contaría varias veces a la misma.
            known = posts.filtered(lambda post, kind=kind: (post.post_type or "").upper() == kind and post._has("reach"))
            stats["reach_posts"] = len(known)
            stats["reach_average"] = round(sum(known.mapped("reach")) / len(known)) if known else None
            stats["video_views"] = stats["views"] if kind in ("VIDEO", "REEL") else 0
        return {
            "account_metrics": {
                "followers_count": followers[-1] if followers else extra.get("followers_count"),
                "media_count": extra.get("media_count"),
            },
            "totals": {
                "reach": extra.get("reach"), "accounts_engaged": extra.get("accounts_engaged"),
                "follows_and_unfollows": extra.get("follows_and_unfollows"),
                "views": self._sum_days(days, "views"), "profile_views": self._sum_days(days, "profile_views"),
                "total_interactions": self._sum_days(days, "interactions"),
                "likes": self._sum_days(days, "likes"), "comments": self._sum_days(days, "comments"),
                "shares": self._sum_days(days, "shares"), "saves": self._sum_days(days, "saves"),
                "reach_daily_average": round(sum(reach) / len(reach)) if reach else None,
                "reach_daily_max": max(reach) if reach else None,
                **self._views_split(days),
            },
            # Solo en períodos sueltos de más de 30 días; por mes se compara el alcance diario promedio.
            "tramos": [] if self.month else extra.get("tramos") or [],
            "summary_by_type": {
                kind: stats for kind, stats in summary.items()
                if any(value for name, value in stats.items() if name != "posts")},
            "top_posts": [{
                "post_row_id": post.id, "media_type": (post.post_type or "").upper(),
                "caption": (post.message or "")[:100], "permalink": post.url, "views": _value(post, "views"),
                "reach": _value(post, "reach"), "total_interactions": _value(post, "interactions"),
                "likes": _value(post, "likes"), "comments": _value(post, "comments"),
                "shares": _value(post, "shares"), "saved": _value(post, "saves"),
                "video_views": post.views if post.post_type in ("video", "reel") else 0,
            } for post in posts.sorted("reach", reverse=True)[:TOP_POSTS]],
        }

    def _payload_tiktok(self, days, posts, extra, start):
        followers = days.filtered(lambda day: day._has("followers")).sorted("date").mapped("followers")
        user = {key: extra.get(key) for key in (
            "display_name", "username", "following_count", "likes_count", "video_count")}
        return {
            "user": {**user, "follower_count": followers[-1] if followers else extra.get("follower_count")},
            "resumen": {
                "total_videos": len(posts), **{f"total_{metric}": sum(posts.mapped(metric))
                                               for metric in ("views", "likes", "comments", "shares")}},
            "top_posts": [{
                "post_row_id": post.id, "message": post.message, "post_url": post.url, "post_type": "Video",
                **{metric: _value(post, metric) for metric in ("views", "likes", "comments", "shares")},
            } for post in posts.sorted("views", reverse=True)[:TOP_POSTS]],
        }

    def _payload_linkedin(self, days, posts, extra, start):
        followers = days.filtered(lambda day: day._has("followers")).sorted("date").mapped("followers")
        page_views = self._sum_days(days, "profile_views")
        rates = [post.interactions / post.views if post.views else 0 for post in posts]
        summary = _by_type(posts, {
            "reach": "views", "views": "views", "reactions": "likes", "comments": "comments",
            "shares": "shares", "clicks": "clicks"}, lambda post: post.post_type or "Post")
        if not any(value for name, value in summary.get("Post", {}).items() if name != "posts"):
            summary.pop("Post", None)
        return {
            "totals": {
                # Igual que el reporte del proyecto: vistas de publicaciones más visitas a la página.
                "page_impressions": sum(posts.mapped("views")) + (page_views or 0),
                "page_views_total": page_views,
                "page_followers": followers[-1] if followers else extra.get("followers_count"),
                "page_new_followers": self._sum_days(days, "followers_gained"),
                "page_clicks_total_from_shares": sum(posts.mapped("clicks")),
                "page_post_engagements": round(sum(rates) / len(rates) * 100, 2) if rates else 0.0,
            },
            "post_type_summary": summary,
            "top_posts": [{
                "post_row_id": post.id, "type": post.post_type or "Post", "message": post.message,
                "permalink": post.url, "views": _value(post, "views"), "reactions": _value(post, "likes"),
                "comments": _value(post, "comments"), "shares": _value(post, "shares"),
                "clicks": _value(post, "clicks"),
            } for post in posts.sorted(lambda p: (p.views, p.likes, p.comments), reverse=True)[:TOP_POSTS]],
        }

    # ------------------------------------------------------------------
    # Botones
    # ------------------------------------------------------------------
    def _saved_report(self):
        self.ensure_one()
        if not self.report_json:
            raise ValidationError(_("Primero toca Obtener Datos."))
        return json.loads(self.report_json)

    def action_print_report(self):
        self._saved_report()
        return self.env.ref("gl_geniolibre.gl_social_report_pdf").report_action(self)

    def action_open_research(self):
        """Lleva este cliente y período a Inteligencia de Marketing, que consulta a la IA."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window", "name": _("Nueva investigación"),
            "res_model": "gl.marketing.intelligence", "view_mode": "form",
            "context": {
                "default_name": "%s, %s a %s" % (self.partner_id.name, self.date_start, self.date_end),
                "default_partner_id": self.partner_id.id, "default_discovery_sources": "owned",
                "default_date_start": self.date_start, "default_date_end": self.date_end,
            },
        }

    def _printable_report(self):
        """Datos listos para imprimir: imágenes guardadas y rayas donde no hay dato."""
        def dashes(value):
            if isinstance(value, dict):
                return {key: dashes(item) for key, item in value.items()}
            if isinstance(value, list):
                return [dashes(item) for item in value]
            return "—" if value is None else value

        def picture(record):
            return record.image and "data:image/jpeg;base64," + base64.b64encode(record.image.content).decode()

        data = dashes(self._saved_report())
        for network, _label in NETWORKS:
            for post in data[f"{network}_data"].get("top_posts", []):
                url = picture(self.env["gl.social.post"].browse(post["post_row_id"]).exists())
                post.update(picture_url=url, media_url=url, thumbnail_url=url)
                for key in ("message", "caption"):
                    if key in post:
                        post[key] = report_text(post[key], COPY_LENGTH)
        adsets = data["meta_ads_data"].get("adsets", [])
        previews = {preview.external_id: preview for preview in self.env["gl.ads.adset"].search([
            ("external_id", "in", [adset["adset_id"] for adset in adsets])])}
        for adset in adsets:
            preview = previews.get(adset["adset_id"])
            if preview:
                names = [name.split() for name in (preview.ad_names or "").splitlines()]
                adset["ad_names"] = [
                    f"{i}. {' '.join(words[:10])}{'...' if len(words) > 10 else ''}"
                    for i, words in enumerate(names, 1)]
                adset["thumbnail_url"] = picture(preview)
            adset["ad_names"] = [report_text(name) for name in adset.get("ad_names", [])]
            adset["campaign_name"] = report_text(adset.get("campaign_name"))
        for item in [*adsets, *data["meta_ads_data"].get("campaigns", []),
                     *data["google_ads_data"].get("campaigns", [])]:
            item["name"] = report_text(item["name"])
        return data


class GlSocialReportTemplate(models.AbstractModel):
    _name = "report.gl_geniolibre.gl_social_report_template"
    _description = "Reporte de Marketing desde Métricas Sociales"

    def _get_report_values(self, docids, data=None):
        reports = self.env["gl.social.reports"].browse(docids)
        reports.check_access("read")
        return {
            "doc_ids": docids, "doc_model": reports._name, "docs": reports,
            "report_data": {report.id: report._printable_report() for report in reports},
        }
