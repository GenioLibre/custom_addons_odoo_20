# -*- coding: utf-8 -*-
"""Prioridad Facebook/Instagram/TikTok/LinkedIn e importación de reportes propios.

No atribuye acceso a métricas de competidores ni consulta APIs sin permisos.
"""
import hashlib
import json
import logging

from odoo import fields, models, _
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)

SOCIAL_NETWORKS = ("facebook", "instagram", "tiktok", "linkedin")
METRIC_WORDS = (
    "reach", "impression", "view", "follow", "like", "comment", "share",
    "click", "engag", "interaction", "save", "play", "watch",
    "alcance", "impresion", "vista", "seguido", "me_gusta",
    "comentario", "compart", "interaccion", "reproduccion",
)
PLATFORM_KEYS = {
    "facebook": "facebook", "fb": "facebook",
    "instagram": "instagram", "ig": "instagram",
    "tiktok": "tiktok", "tik_tok": "tiktok",
    "linkedin": "linkedin", "linked_in": "linkedin",
}


def _social_sections(payload):
    """Extraer únicamente objetos identificados explícitamente por red social."""
    if not isinstance(payload, (dict, list)):
        return {}
    found = {}
    containers = [payload]
    if isinstance(payload, dict):
        for key in ("redes", "networks", "platforms", "social", "redes_sociales"):
            child = payload.get(key)
            if isinstance(child, (dict, list)):
                containers.append(child)
    for root in containers:
        if isinstance(root, dict):
            for key, value in root.items():
                network = PLATFORM_KEYS.get(str(key).strip().lower().replace(" ", "_"))
                if network and isinstance(value, (dict, list)):
                    found[network] = value
        elif isinstance(root, list):
            for item in root:
                if not isinstance(item, dict):
                    continue
                label = (item.get("red") or item.get("platform") or item.get("network") or "")
                network = PLATFORM_KEYS.get(str(label).strip().lower().replace(" ", "_"))
                if network:
                    found[network] = item
    return found


def _numeric_metrics(payload):
    """Lista limitada de métricas NUMÉRICAS; descartar IDs, usuarios y textos personales."""
    values = {}
    def walk(value, depth=0):
        if depth > 3 or len(values) >= 30:
            return
        if isinstance(value, dict):
            for key, item in value.items():
                key_normal = str(key).lower().replace("-", "_").replace(" ", "_")
                if key_normal.endswith(("_id", "_token", "_phone", "_email")) or key_normal in ("id", "token", "phone", "email"):
                    continue
                if any(term in key_normal for term in METRIC_WORDS):
                    if isinstance(item, (int, float)) and not isinstance(item, bool):
                        values[key_normal[:80]] = item
                    elif isinstance(item, dict) and isinstance(item.get("value"), (int, float)) and not isinstance(item["value"], bool):
                        values[key_normal[:80]] = item["value"]
                if isinstance(item, (dict, list)):
                    walk(item, depth + 1)
        elif isinstance(value, list):
            for item in value[:30]:
                walk(item, depth + 1)
    # Un resumen propio separa totales y publicaciones: mezclar ambos pisaría los totales.
    if isinstance(payload, dict) and isinstance(payload.get("totals"), dict):
        payload = payload["totals"]
    walk(payload)
    return dict(list(values.items())[:30])


class GlMarketingIntelligenceSocial(models.Model):
    _inherit = "gl.marketing.intelligence"

    social_facebook = fields.Boolean("Facebook", default=True)
    social_instagram = fields.Boolean("Instagram", default=True)
    social_tiktok = fields.Boolean("TikTok", default=True)
    social_linkedin = fields.Boolean("LinkedIn", default=True)

    discovery_sources = fields.Selection(
        selection_add=[("owned", "Métricas propias registradas en Odoo")],
        ondelete={"owned": "set default"}, default="owned",
    )
    include_ads = fields.Boolean("Anuncios (Meta Ads y Google Ads)", default=True)
    content_flow_ids = fields.One2many("gl.contenido.flujo", "marketing_research_id", string="Planes de contenido")
    imported_social_at = fields.Datetime("Última importación de reportes", readonly=True)

    def _active_social_networks(self):
        self.ensure_one()
        return [
            name for name in SOCIAL_NETWORKS
            if getattr(self, "social_%s" % name)
        ]

    def _fingerprint(self):
        self.ensure_one()
        context = json.dumps(self._active_social_networks(), sort_keys=True)
        return hashlib.sha256((super()._fingerprint() + context).encode("utf-8")).hexdigest()

    def _build_prompt(self):
        self.ensure_one()
        selected = self._active_social_networks()
        if not selected:
            raise ValidationError(_("Activa al menos una red social para analizar."))
        return super()._build_prompt() + (
            "\n\nREDES DEL CLIENTE: %s. Prioriza estas plataformas. "
            "Las referencias de YouTube y Google Trends son SOLO complementarias. "
            "Las métricas propias proceden de Métricas Sociales, guardadas en Odoo: "
            "no equivalen a una consulta en vivo ni a métricas públicas de competidores. "
            "En ellas, una métrica ausente es un dato no entregado, no un cero; distingue "
            "visualizaciones orgánicas de pagadas y compara tipos, días y horas solo si hay "
            "suficientes publicaciones. "
            "No inventes información de publicaciones no incluida en las evidencias. "
            "Crea ideas originales específicas para las redes activadas."
        ) % ", ".join(selected)

    def _run_collection(self):
        self.ensure_one()
        if self.discovery_sources != "owned":
            return super()._run_collection()
        if self.state != "draft":
            raise ValidationError(_("Reabre la investigación antes de recopilar datos."))
        selected = self._active_social_networks()
        if not selected:
            raise ValidationError(_("Selecciona al menos una red social."))
        before = self._fingerprint()
        discovered = self._stored_metrics_references(selected)
        # Con datos por día, los reportes sueltos de esa red solo repetirían lo mismo.
        direct = {values["platform"] for values in discovered}
        self.reference_ids.filtered(lambda ref: (
            ref.source_origin == "odoo_social_report" and ref.platform in direct
            and (ref.external_id or "").startswith("odoo-report:"))).sudo().unlink()
        domain = [("partner_id", "=", self.partner_id.id), ("data_json", "!=", False)]
        if self.date_start:
            domain += ["|", ("date_end", "=", False), ("date_end", ">=", self.date_start)]
        if self.date_end:
            domain += ["|", ("date_start", "=", False), ("date_start", "<=", self.date_end)]
        # Los de meses viejos quedaron archivados al pasar a un registro por cliente.
        reports = self.env["gl.social.reports"].with_context(active_test=False).search(domain, order="date_end desc, id desc", limit=24)
        for report in reports:
            try:
                payload = json.loads(report.data_json)
            except (ValueError, TypeError):
                _logger.info("Reporte social %s omitido: JSON inválido", report.id)
                continue
            sections = _social_sections(payload)
            for platform in selected:
                if platform not in sections or platform in direct:
                    continue
                metrics = _numeric_metrics(sections[platform])
                if not metrics:
                    continue
                observed = report.date_end or report.date_start or fields.Date.today()
                start = fields.Date.to_string(report.date_start) if report.date_start else "sin fecha"
                end = fields.Date.to_string(report.date_end) if report.date_end else "sin fecha"
                discovered.append({
                    "source_origin": "odoo_social_report",
                    "external_id": "odoo-report:%s:%s" % (report.id, platform),
                    "kind": "internal", "platform": platform,
                    "name": "Métricas propias %s (%s a %s)" % (platform.title(), start, end),
                    "url": False, "observed_on": observed,
                    "notes": "Origen: reporte interno Odoo ID %s, cliente %s, periodo %s - %s. "
                             "Datos reportados; no se consultaron APIs ahora. Métricas: %s"
                             % (report.id, self.partner_id.name, start, end,
                                json.dumps(metrics, ensure_ascii=False, sort_keys=True)),
                })
        created, refreshed = self._save_discovery(discovered)
        summary = (
            "Métricas Sociales: %s referencias nuevas, %s actualizadas (%s)."
        ) % (created, refreshed, ", ".join(sorted({v["platform"] for v in discovered})) or "sin datos del cliente")
        self.write({
            "imported_social_at": fields.Datetime.now(),
            "last_collected_at": fields.Datetime.now(),
            "collection_summary": summary,
        })
        self._forget_stale_analysis(before)
        return summary

    def _metrics_period(self):
        return self.env["gl.social.daily"]._ai_period(self.date_start, self.date_end)

    def _stored_metrics_references(self, networks):
        """Una fuente por red y por plataforma de anuncios, con lo guardado por día."""
        start, end = self._metrics_period()
        context = self.env["gl.social.daily"]._ai_context(self.partner_id, start, end, networks)
        sections = dict(context.get("redes") or {})
        if self.include_ads:
            sections.update(context.get("anuncios") or {})
        labels = dict(self.env["gl.marketing.reference"]._fields["platform"].selection)
        result = []
        for platform, data in sections.items():
            totals = data.get("totales") or data["resumen"]
            result.append({
                "source_origin": "odoo_social_report", "external_id": "odoo-metrics:%s" % platform,
                "kind": "internal", "platform": platform, "url": False, "observed_on": end,
                "name": "Métricas propias %s (%s a %s)" % (labels[platform], start, end),
                "views_count": totals.get("views", 0), "engagement_count": totals.get("interactions", 0),
                "notes": "Origen: Métricas Sociales de Odoo, periodo %s a %s. Datos: %s" % (
                    start, end, json.dumps(data, ensure_ascii=False)),
            })
        return result

    def action_collect_research(self):
        """Antes de resumir completa los días que faltan. La tarea semanal usa lo que
        la tarea nocturna ya guardó."""
        self.ensure_one()
        notes = []
        if self.discovery_sources == "owned" and self.state == "draft" and self._active_social_networks():
            notes = self.env["gl.social.daily"]._ai_sync(
                self.partner_id, *self._metrics_period(), self._active_social_networks(), self.include_ads)
        action = super().action_collect_research()
        if notes:
            self.collection_summary = "\n".join([self.collection_summary, *notes])
            action["params"].update(message=self.collection_summary, type="warning", sticky=True)
        return action

    def action_create_content_plan(self):
        """Abre un plan nuevo del Creador con esta investigación ya puesta."""
        self.ensure_one()
        self.get_strategy_context(self.partner_id, self.project_id)
        return {
            "type": "ir.actions.act_window", "name": _("Nuevo plan de contenido"),
            "res_model": "gl.contenido.flujo", "view_mode": "form",
            "context": {
                "default_name": "%s - plan de contenido" % self.partner_id.name,
                "default_partner_id": self.partner_id.id, "default_project_id": self.project_id.id or False,
                "default_marketing_research_id": self.id, "default_industria": self.industry or "",
                "default_publico_objetivo": self.audience or "", "default_notas": self.goal or "",
                "default_redes_ids": self.env["red.social"].search([]).filtered(
                    lambda red: red.name.strip().lower() in self._active_social_networks()).ids,
            },
        }

    def action_open_content_plans(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("gl_geniolibre.action_gl_contenido_flujo")
        return {**action, "domain": [("marketing_research_id", "=", self.id)]}


class GlMarketingReferenceSocial(models.Model):
    _inherit = "gl.marketing.reference"

    platform = fields.Selection(
        selection_add=[("meta_ads", "Meta Ads"), ("google_ads", "Google Ads")],
        ondelete={"meta_ads": "set default", "google_ads": "set default"},
    )
    source_origin = fields.Selection(
        selection_add=[("odoo_social_report", "Métricas Sociales")],
        ondelete={"odoo_social_report": "set default"},
    )
