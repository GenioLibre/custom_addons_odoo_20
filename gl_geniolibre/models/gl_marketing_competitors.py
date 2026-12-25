# -*- coding: utf-8 -*-
"""Competidores de Instagram con la API oficial (Business Discovery). Solo da datos
públicos de cuentas profesionales; se consulta con la cuenta conectada del cliente."""
import re
from collections import defaultdict
from datetime import timedelta

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError

from ..services.social_http import sanitize_error_message
from .gl_social_ai import AI_POSTS, WEEKDAYS
from .gl_social_metrics import _utc
from .project_marketing import _meta_error_text, _meta_request

MAX_COMPETITORS = 10
MAX_MEDIA = 50
ORIGIN = "instagram_business"
MEDIA_FIELDS = "caption,like_count,comments_count,media_type,media_product_type,permalink,timestamp"
# Lo que devuelve Meta cuando no puede mostrar esa cuenta; el resto de errores es del permiso o del límite.
NOT_AVAILABLE = 110
TYPE_LABELS = {"IMAGE": "imagen", "CAROUSEL_ALBUM": "carrusel", "VIDEO": "video"}


def parse_instagram_accounts(text):
    """Usuarios escritos como nombre, @nombre o enlace al perfil. Devuelve (válidos, inválidos)."""
    found, wrong = [], []
    for word in re.split(r"[\s,;]+", text or ""):
        name = re.sub(r"^(https?://)?(www\.|m\.)?instagram\.com/", "", word, flags=re.IGNORECASE)
        name = re.split(r"[/?#]", name)[0].lstrip("@").lower()
        if not word:
            continue
        if re.fullmatch(r"[a-z0-9._]{1,30}", name):
            found.append(name)
        else:
            wrong.append(word)
    return list(dict.fromkeys(found)), wrong


def _average(values):
    return sum(values) / len(values) if values else 0


class GlMarketingIntelligenceCompetitors(models.Model):
    _inherit = "gl.marketing.intelligence"

    competitor_accounts = fields.Text(
        "Competidores en Instagram", compute="_compute_competitor_accounts", store=True, readonly=False,
        help="Un usuario o enlace por línea. Solo cuentas profesionales públicas. "
             "Se proponen los de la última investigación del cliente.")

    @api.depends("partner_id")
    def _compute_competitor_accounts(self):
        for record in self:
            record.competitor_accounts = record.competitor_accounts or (record.partner_id and self.search([
                ("partner_id", "=", record.partner_id.id), ("competitor_accounts", "!=", False),
                ("id", "not in", record._origin.ids),
            ], order="id desc", limit=1).competitor_accounts)

    @api.constrains("competitor_accounts")
    def _check_competitor_accounts(self):
        for record in self:
            accounts, wrong = parse_instagram_accounts(record.competitor_accounts)
            if wrong:
                raise ValidationError(_("No es un usuario de Instagram: %s") % ", ".join(wrong))
            if len(accounts) > MAX_COMPETITORS:
                raise ValidationError(_("Máximo %s competidores por investigación.") % MAX_COMPETITORS)

    def _run_collection(self):
        before = self._fingerprint()
        summary = super()._run_collection()
        accounts = parse_instagram_accounts(self.competitor_accounts)[0]
        # Un competidor que ya no está en la lista deja de ser evidencia.
        self.reference_ids.filtered(lambda ref: (
            ref.source_origin == ORIGIN and ref.external_id not in accounts)).sudo().unlink()
        if accounts:
            found, errors = self._discover_competitors(accounts)
            created, refreshed = self._save_discovery(found)
            summary = "\n".join([
                summary, _("Competidores de Instagram: %s nuevos, %s actualizados.") % (created, refreshed), *errors])
            self.collection_summary = summary
        self._forget_stale_analysis(before)
        return summary

    def _discover_competitors(self, accounts):
        """Devuelve (referencias, avisos). Un competidor que falla no detiene a los demás."""
        self.ensure_one()
        partner = self.partner_id.sudo()
        if not partner.instagram_page_id or not partner.facebook_page_access_token:
            return [], [_("Para leer competidores, el cliente necesita su Instagram conectado.")]
        found, errors = [], []
        for account in accounts:
            status, payload = self._request_competitor(partner, account, MEDIA_FIELDS + ",view_count")
            if status != 200 and (payload.get("error") or {}).get("code") == 100:
                # Las versiones viejas de la API no conocen view_count.
                status, payload = self._request_competitor(partner, account, MEDIA_FIELDS)
            data = payload.get("business_discovery")
            if status == 200 and data:
                found.append(self._competitor_reference(account, data))
            elif status == 200 or (payload.get("error") or {}).get("code") == NOT_AVAILABLE:
                errors.append(_(
                    "@%s: Instagram no la muestra. No existe, es personal o privada, o tiene límite de edad.") % account)
            else:
                # Permiso, token o límite de consultas: fallaría igual con las demás.
                errors.append(_("Competidores de Instagram: %s") % sanitize_error_message(_meta_error_text(payload)))
                break
        return found, errors

    def _request_competitor(self, partner, account, media_fields):
        return _meta_request("GET", self.env["gl.social.daily"]._graph_url(partner.instagram_page_id), params={
            "fields": f"business_discovery.username({account}){{username,name,biography,followers_count,media_count,"
                      f"media.limit({MAX_MEDIA}){{{media_fields}}}}}",
            "access_token": partner.facebook_page_access_token,
        })

    def _competitor_reference(self, account, data):
        start, end = self._metrics_period()
        tz = self.env.user.tz or "America/Lima"
        posts = []
        media = (data.get("media") or {}).get("data") or []
        for item in media:
            moment = fields.Datetime.context_timestamp(self.with_context(tz=tz), _utc(item["timestamp"]))
            posts.append({
                "moment": moment, "url": item.get("permalink") or "",
                "type": "reel" if item.get("media_product_type") == "REELS" else TYPE_LABELS.get(
                    item.get("media_type"), "otro"),
                "text": " ".join((item.get("caption") or "").split())[:150] or "Sin texto",
                "likes": item.get("like_count"), "comments": item.get("comments_count") or 0,
                "views": item.get("view_count"),
                # Instagram omite los me gusta cuando la cuenta los oculta: sin dato, no cero.
                "interactions": None if item.get("like_count") is None else (
                    item["like_count"] + (item.get("comments_count") or 0)),
            })
        # Con la lista llena, lo anterior a la publicación más vieja no se vio.
        if len(media) >= MAX_MEDIA:
            start = max(start, min(post["moment"].date() for post in posts))
        posts = [post for post in posts if start <= post["moment"].date() <= end]
        return {
            "source_origin": ORIGIN, "external_id": account, "kind": "competitor", "platform": "instagram",
            "name": f"@{account}", "url": f"https://www.instagram.com/{account}/",
            "observed_on": fields.Date.context_today(self),
            "engagement_count": sum(post["interactions"] or 0 for post in posts),
            "notes": self._competitor_notes(account, data, posts, start, end),
        }

    def _competitor_notes(self, account, data, posts, start, end):
        followers = data.get("followers_count")
        lines = [
            f"Datos públicos de la API oficial de Instagram. @{account}, {data.get('name') or 'sin nombre'}.",
            f"Biografía: {' '.join((data.get('biography') or 'sin biografía').split())[:300]}",
            f"Seguidores: {'sin dato' if followers is None else followers}. "
            f"Publicaciones en total: {data.get('media_count', 'sin dato')}.",
            f"Del {start} al {end}: {len(posts)} publicaciones vistas, "
            f"{len(posts) / ((end - start + timedelta(days=1)).days / 7):.1f} por semana.",
        ]
        known = [post for post in posts if post["interactions"] is not None]
        if len(known) < len(posts):
            lines.append(f"{len(posts) - len(known)} publicaciones ocultan los me gusta y no entran en los promedios.")
        if known:
            average = _average([post["interactions"] for post in known])
            rate = f", {average / followers * 100:.2f}% de sus seguidores" if followers else ""
            lines.append(f"Promedio por publicación: {_average([p['likes'] for p in known]):.0f} me gusta y "
                         f"{_average([p['comments'] for p in known]):.0f} comentarios{rate}.")
            for label, key in (
                ("Por tipo", lambda post: post["type"]),
                ("Por día", lambda post: WEEKDAYS[post["moment"].weekday()]),
                ("Por hora", lambda post: f"{post['moment'].hour:02d}:00"),
            ):
                groups = defaultdict(list)
                for post in known:
                    groups[key(post)].append(post["interactions"])
                ranking = sorted(groups.items(), key=lambda item: -_average(item[1]))[:AI_POSTS]
                lines.append(f"{label} (interacciones promedio): " + "; ".join(
                    f"{name} {_average(values):.0f} en {len(values)} publicaciones" for name, values in ranking) + ".")
            lines.append("Publicaciones con más interacciones:")
            for post in sorted(known, key=lambda post: -post["interactions"])[:AI_POSTS]:
                views = "" if post["views"] is None else f", {post['views']} vistas"
                lines.append(f"- {post['moment']:%Y-%m-%d %H:%M}, {post['type']}, {post['likes']} me gusta, "
                             f"{post['comments']} comentarios{views}: {post['text']} {post['url']}")
        lines.append("Instagram no da alcance, guardados, compartidos ni anuncios de otras cuentas.")
        return "\n".join(lines)


class GlMarketingReferenceCompetitors(models.Model):
    _inherit = "gl.marketing.reference"

    source_origin = fields.Selection(
        selection_add=[(ORIGIN, "Instagram (competidor)")], ondelete={ORIGIN: "set default"})
