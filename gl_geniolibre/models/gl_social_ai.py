# -*- coding: utf-8 -*-
"""Resumen de Métricas Sociales para la IA. Lo usan Inteligencia de Marketing y el
Creador de Contenido, para que los dos trabajen con los mismos números guardados."""
import json
import time
from datetime import timedelta

from odoo import api, fields, models

from .gl_social_metrics import NETWORKS, POST_METRICS

AI_ORIGIN = "metricas_sociales"
AI_DAYS = 90
AI_POSTS = 5
WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
COMPARED = ("views", "interactions", "followers_gained", "profile_views", "clicks")
AI_NOTES = [
    "Una métrica que no aparece es un dato que la red no entregó: no es cero.",
    "views_paid son visualizaciones de anuncios; views_organic, las que consiguió el contenido solo.",
    "Las visualizaciones de una publicación pueden incluir anuncios.",
    "Las publicaciones llevan su total acumulado; las más nuevas tuvieron menos tiempo para crecer.",
]


class GlSocialDailyAi(models.Model):
    _inherit = "gl.social.daily"

    @api.model
    def _ai_period(self, date_from=False, date_to=False):
        """Rango con datos posibles. Un período futuro o vacío pasa a los últimos 90 días cerrados."""
        last = self._last_closed_day()
        date_to = min(date_to or last, last)
        if not date_from or date_from > date_to:
            date_from = date_to - timedelta(days=AI_DAYS - 1)
        return date_from, date_to

    @api.model
    def _ai_context(self, partner, date_from, date_to, networks=None):
        """Lo guardado en el rango, resumido. No consulta internet. {} si no hay nada."""
        summary = self._range_summary(partner, date_from, date_to, networks)
        days = (date_to - date_from).days + 1
        before = self._range_summary(
            partner, date_from - timedelta(days=days), date_from - timedelta(days=1), networks)
        result = {}
        for network, data in summary.items():
            posts = self._range_records(partner, network, date_from, date_to)[1]
            section = {
                "totales": data["totals"], "dias_con_datos": f"{data['dias_con_datos']} de {days}",
                "publicaciones": data["publicaciones"],
            }
            if data["metricas_incompletas"]:
                section["metricas_con_dias_sin_dato"] = data["metricas_incompletas"]
            changes = self._ai_changes(data, before.get(network), days)
            if changes:
                section["cambio_vs_periodo_anterior_pct"] = changes
            if posts:
                section.update({
                    "por_tipo": self._ai_averages(posts, lambda post: post.post_type or "otro"),
                    "por_dia_semana": self._ai_averages(posts, lambda post: WEEKDAYS[self._ai_local(post).weekday()]),
                    "por_hora": self._ai_averages(posts, lambda post: f"{self._ai_local(post).hour:02d}:00"),
                    "mejores_publicaciones": self._ai_posts(posts, True),
                })
                if len(posts) > AI_POSTS * 2:
                    section["publicaciones_mas_flojas"] = self._ai_posts(posts, False)
            result[network] = section
        ads = self._ai_ads(partner, date_from, date_to)
        if not result and not ads:
            return {}
        return {
            "origen": AI_ORIGIN, "cliente": partner.name,
            "periodo": {"inicio": fields.Date.to_string(date_from), "fin": fields.Date.to_string(date_to)},
            "notas": AI_NOTES, "redes": result, "anuncios": ads,
        }

    @api.model
    def _ai_text(self, data):
        """El mismo resumen en texto corto: cada nombre de métrica se escribe una vez, sin perder datos."""
        def dump(value):
            return json.dumps(value, ensure_ascii=False)

        def pairs(values):
            return ", ".join(f"{key} {value if isinstance(value, (int, float)) else dump(value)}"
                             for key, value in values.items())

        def table(rows, columns):
            """Una fila por línea. El guion es "sin dato"; el texto libre va al final."""
            lines = [" | ".join(columns)]
            for row in rows:
                lines.append(" | ".join("-" if row.get(col) in (None, False, "") and row.get(col) != 0
                                        else str(row[col]) for col in columns))
            return lines

        lines = [f"Periodo: {data['periodo']['inicio']} a {data['periodo']['fin']}"]
        lines += [f"- {note}" for note in data["notas"]]
        lines.append("- En las tablas, un guion (-) es sin dato.")
        for network, section in data["redes"].items():
            section = dict(section)
            lines += ["", f"[{network}] {section.pop('publicaciones')} publicaciones; "
                          f"{section.pop('dias_con_datos')} días con datos"]
            for key, value in section.items():
                if key in ("mejores_publicaciones", "publicaciones_mas_flojas"):
                    known = [metric for metric in POST_METRICS if any(metric in row for row in value)]
                    lines += [f"{key}:", *table(value, ["fecha", "tipo", *known, "texto"])]
                elif key in ("por_tipo", "por_dia_semana", "por_hora"):
                    lines.append(f"{key} (publicaciones/views_promedio/interactions_promedio): " + "; ".join(
                        f"{name} " + "/".join(str(stats.get(k, "-")) for k in (
                            "publicaciones", "views_promedio", "interactions_promedio"))
                        for name, stats in value.items()))
                else:
                    lines.append(f"{key}: " + (pairs(value) if isinstance(value, dict) else dump(value)))
        for source, section in data["anuncios"].items():
            lines += ["", f"[anuncios {source}]"]
            for key, value in section.items():
                if value and isinstance(value, list) and all(isinstance(row, dict) for row in value):
                    columns = list(dict.fromkeys(col for row in value for col in row))
                    lines += [f"{key}:", *table(value, columns)]
                elif value:
                    lines.append(f"{key}: " + (pairs(value) if isinstance(value, dict) else dump(value)))
        return "\n".join(lines)

    @api.model
    def _ai_local(self, post):
        # Hora de quien mira; sin zona configurada, la de Perú.
        tz = self.env.user.tz or "America/Lima"
        return fields.Datetime.context_timestamp(self.with_context(tz=tz), post.published_at)

    @api.model
    def _ai_changes(self, now, before, days):
        # Solo se compara con los dos períodos casi completos: si no, el cambio sería falso.
        if not before or min(now["dias_con_datos"], before["dias_con_datos"]) < days * 0.9:
            return {}
        incomplete = {*now["metricas_incompletas"], *before["metricas_incompletas"]}
        return {
            metric: round((now["totals"][metric] / before["totals"][metric] - 1) * 100, 1)
            for metric in COMPARED
            if metric not in incomplete and now["totals"].get(metric) is not None and before["totals"].get(metric)
        }

    @api.model
    def _ai_averages(self, posts, key):
        groups = {}
        for post in posts:
            groups.setdefault(key(post), self.env["gl.social.post"])
            groups[key(post)] |= post
        result = {}
        for name, group in groups.items():
            stats = {"publicaciones": len(group)}
            for metric in ("views", "interactions"):
                known = group.filtered(lambda post, metric=metric: post._has(metric))
                if known:
                    stats[f"{metric}_promedio"] = round(sum(known.mapped(metric)) / len(known))
            result[name] = stats
        return dict(sorted(result.items(), key=lambda item: -item[1].get("views_promedio", 0)))

    @api.model
    def _ai_posts(self, posts, best):
        known = posts.filtered(lambda post: post._has("views"))
        return [{
            "fecha": self._ai_local(post).strftime("%Y-%m-%d %H:%M"), "tipo": post.post_type, "texto": post.message,
            **{metric: post[metric] for metric in POST_METRICS if post._has(metric)},
        } for post in known.sorted(lambda p: (p.views, p.interactions), reverse=best)[:AI_POSTS]]

    @api.model
    def _ai_ads(self, partner, date_from, date_to):
        Ads = self.env["gl.ads.daily"]
        result = {}
        meta = Ads._meta_ads_report(partner, date_from, date_to, {})
        if meta:
            summary = meta["summary"]
            result["meta_ads"] = {
                "resumen": {key: summary[key] for key in (
                    "account_currency", "spend", "impressions", "clicks", "ctr", "cpc", "total_campaigns",
                    "total_conversaciones")},
                "campanas": [{key: campaign[key] for key in ("name", "spend", "impressions", "clicks", "ctr", "cpc")}
                             for campaign in meta["campaigns"][:AI_POSTS]],
                "mejores_conjuntos_por_ctr": [
                    {key: adset[key] for key in ("name", "campaign_name", "spend", "clicks", "ctr", "cpc")}
                    for adset in sorted(meta["adsets"], key=lambda item: -item["ctr"])[:AI_POSTS]],
            }
        google = Ads._google_ads_report(partner, date_from, date_to)
        if google:
            result["google_ads"] = {
                "resumen": google["summary"],
                "campanas": [{key: campaign[key] for key in ("name", "cost", "impressions", "clicks", "all_conversions")}
                             for campaign in google["campaigns"][:AI_POSTS]],
                "palabras_clave": google["keywords_summary"],
            }
        return result

    @api.model
    def _ai_sync(self, partner, date_from, date_to, networks=None, ads=True, seconds=45):
        """Completa los días que faltan antes de resumir. Devuelve avisos legibles."""
        deadline = time.monotonic() + seconds
        Ads = self.env["gl.ads.daily"]
        errors = Ads._sync_ads(partner, date_from, date_to, None if ads else [], deadline)
        errors.update(self._sync_range(partner, date_from, date_to, networks, deadline))
        labels = {**dict(NETWORKS), "meta_ads": "Meta Ads", "google_ads": "Google Ads"}
        return [f"{labels[key]}: {text}" for key, text in errors.items()]
