# -*- coding: utf-8 -*-
"""Revisión diaria de los tokens de las redes: renueva lo que se puede y avisa de lo que no."""
import json
import logging
from datetime import datetime, timedelta, timezone

import requests
from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from ..services.social_http import response_error_message, sanitize_error_message

_logger = logging.getLogger(__name__)
HTTP_TIMEOUT = 30
WARN_DAYS = 10
REMIND_DAYS = 7
ALERT_KEY = "gl_tokens.last_alert"
LINKEDIN_URL = "https://www.linkedin.com/oauth/v2/"
CHECK_ERRORS = (ValidationError, requests.exceptions.RequestException, ValueError, TypeError, KeyError, AttributeError)


class GlTokenHealth(models.AbstractModel):
    _name = "gl.token.health"
    _description = "Revisión de tokens de redes"

    @api.model
    def _check_all(self):
        """[{key, name, ok, text}] de cada conexión en uso. `key` cambia cuando el problema empeora."""
        results = []
        for label, check in (("TikTok", self._check_tiktok), ("Meta", self._check_meta),
                             ("LinkedIn", self._check_linkedin), ("Google", self._check_google)):
            try:
                results += check()
            except CHECK_ERRORS as err:
                # Un corte de internet no es un token malo: queda en el log y se repite mañana.
                _logger.warning("No se pudo revisar el token de %s: %s", label, sanitize_error_message(err))
                results.append(self._result(label, True, "no se pudo revisar ahora. Prueba más tarde.", "unknown"))
        return results

    @api.model
    def _result(self, name, ok, text, level=""):
        return {"key": f"{name}:{level}", "name": name, "ok": ok, "text": text}

    # ------------------------------------------------------------------
    # TikTok: uno por cliente
    # ------------------------------------------------------------------
    @api.model
    def _check_tiktok(self):
        results = []
        for partner in self.env["res.partner"].sudo().search([("tiktok_access_token", "!=", False)]):
            name = f"TikTok de {partner.display_name}"
            if not partner.tiktok_refresh_token:
                results.append(self._result(name, False, "no tiene clave para renovarse. Vuelve a conectar la cuenta.", "none"))
                continue
            try:
                partner._tiktok_fresh_token(check=True)
                results.append(self._result(name, True, "funciona."))
            except ValidationError as err:
                results.append(self._result(name, False, sanitize_error_message(err), "refused"))
        return results

    # ------------------------------------------------------------------
    # Meta: el usuario del sistema y las páginas de los clientes
    # ------------------------------------------------------------------
    @api.model
    def _check_meta(self):
        partners = self.env["res.partner"].sudo().search([("facebook_page_id", "!=", False)])
        icp = self.env["ir.config_parameter"].sudo()
        if not partners and not icp.get_str("gl_facebook.meta_system_user_access_token"):
            return []
        self.env["res.config.settings"].sudo()._cron_meta_system_user_token_maintenance()
        state = icp.get_str("gl_facebook.meta_system_user_token_state")
        error = icp.get_str("gl_facebook.meta_system_user_token_last_error") or ""
        expires = fields.Datetime.to_datetime(icp.get_str("gl_facebook.meta_system_user_token_expires_at") or False)
        name = "Meta (usuario del sistema)"
        if state == "valid":
            days = f"vence en {self._days_left(expires)} días y se renueva solo." if expires else "no vence."
            results = [self._result(name, True, f"funciona, {days}")]
        else:
            problem = {
                "missing": "no hay token configurado.", "invalid": "Meta ya no lo acepta.", "expired": "está vencido.",
                "expiring_soon": f"vence en {self._days_left(expires)} días y no se pudo renovar.",
            }.get(state, "estado desconocido.")
            results = [self._result(
                name, False, f"{problem} {error} Revísalo en Ajustes, GenioLibre.".replace("  ", " "), state)]
        for partner in partners.filtered("facebook_page_token_error"):
            results.append(self._result(
                f"Página de Facebook de {partner.display_name}", False, partner.facebook_page_token_error, "error"))
        return results

    # ------------------------------------------------------------------
    # LinkedIn: uno para toda la agencia
    # ------------------------------------------------------------------
    @api.model
    def _linkedin_app(self):
        icp = self.env["ir.config_parameter"].sudo()
        return {"client_id": icp.get_str("linkedin.client_id"), "client_secret": icp.get_str("linkedin.client_secret")}

    @api.model
    def _linkedin_store(self, data):
        """Guarda la respuesta de LinkedIn. La clave de renovación solo llega si la app está autorizada."""
        icp = self.env["ir.config_parameter"].sudo()
        icp.set_str("linkedin.access_token", data["access_token"])
        icp.set_str("linkedin.token_expiry", data.get("expires_in"))
        icp.set_str("linkedin.refresh_token", data.get("refresh_token"))

    @api.model
    def _linkedin_expires_at(self, token):
        """Vencimiento en UTC según LinkedIn; None si no se sabe. Un token rechazado ya venció."""
        response = requests.post(
            LINKEDIN_URL + "introspectToken", data={**self._linkedin_app(), "token": token}, timeout=HTTP_TIMEOUT)
        if response.status_code == 200:
            data = response.json()
            if not data.get("active"):
                return datetime(2000, 1, 1)
            if data.get("expires_at"):
                return datetime.fromtimestamp(int(data["expires_at"]), timezone.utc).replace(tzinfo=None)
        # LinkedIn no contestó eso: se calcula con el día en que se guardó.
        params = self.env["ir.config_parameter"].sudo()
        seconds = params.get_str("linkedin.token_expiry") or ""
        saved = params.search([("key", "=", "linkedin.access_token")], limit=1).write_date
        return saved + timedelta(seconds=int(seconds)) if seconds.isdigit() and saved else None

    @api.model
    def _check_linkedin(self):
        icp = self.env["ir.config_parameter"].sudo()
        token = icp.get_str("linkedin.access_token")
        if not token:
            return []
        refresh = icp.get_str("linkedin.refresh_token")
        expires = self._linkedin_expires_at(token)
        if expires is None:
            return [self._result("LinkedIn", True, "conectado, pero no se sabe cuándo vence.", "unknown")]
        error = ""
        if refresh and self._days_left(expires) <= WARN_DAYS:
            response = requests.post(LINKEDIN_URL + "accessToken", data={
                **self._linkedin_app(), "grant_type": "refresh_token", "refresh_token": refresh}, timeout=HTTP_TIMEOUT)
            data = response.json() if response.status_code == 200 else {}
            if data.get("access_token"):
                self._linkedin_store({"refresh_token": refresh, **data})
                expires = fields.Datetime.now() + timedelta(seconds=int(data.get("expires_in") or 0))
            else:
                error = f" No se pudo renovar: {response_error_message(response)}"
        days = self._days_left(expires)
        if days > WARN_DAYS:
            how = "se renueva solo" if refresh else "LinkedIn no dio clave para renovarlo solo: te aviso antes"
            return [self._result("LinkedIn", True, f"funciona, vence en {days} días ({how}).")]
        when = f"vence en {days} días" if expires > fields.Datetime.now() else "está vencido"
        return [self._result(
            "LinkedIn", False, f"{when}. Ve a Ajustes, GenioLibre, y toca Conectar con Linkedin.{error}",
            "expired" if days <= 0 else "3" if days <= 3 else "10")]

    # ------------------------------------------------------------------
    # Google: la clave de renovación no vence sola, pero se puede perder
    # ------------------------------------------------------------------
    @api.model
    def _check_google(self):
        icp = self.env["ir.config_parameter"].sudo()
        refresh = icp.get_str("gl_google.refresh_token")
        if not refresh:
            return []
        response = requests.post("https://oauth2.googleapis.com/token", timeout=HTTP_TIMEOUT, data={
            "client_id": icp.get_str("gl_google.client_id"), "client_secret": icp.get_str("gl_google.client_secret"),
            "grant_type": "refresh_token", "refresh_token": refresh})
        if response.status_code == 200:
            return [self._result("Google", True, "funciona.")]
        if response.status_code >= 500:
            raise ValidationError(f"Google respondió {response.status_code}")
        reason = (response.json() or {}).get("error")
        text = "la clave venció o fue retirada" if reason == "invalid_grant" else f"Google la rechazó ({reason})"
        return [self._result("Google", False, f"{text}. Vuelve a conectar Google en Ajustes, GenioLibre.", "refused")]

    @api.model
    def _days_left(self, expires):
        return max(0, (expires - fields.Datetime.now()).days) if expires else 0

    # ------------------------------------------------------------------
    # Aviso
    # ------------------------------------------------------------------
    @api.model
    def _cron_check(self):
        problems = [item for item in self._check_all() if not item["ok"]]
        icp = self.env["ir.config_parameter"].sudo()
        if not problems:
            icp.set_str(ALERT_KEY, "")
            return
        try:
            last = json.loads(icp.get_str(ALERT_KEY) or "{}")
        except ValueError:
            last = {}
        now, keys = fields.Datetime.now(), sorted(item["key"] for item in problems)
        sent = fields.Datetime.to_datetime(last.get("sent") or False)
        # Un problema ya avisado se recuerda cada semana, no cada noche.
        if set(keys) <= set(last.get("keys") or []) and sent and now - sent < timedelta(days=REMIND_DAYS):
            return
        if self._send_alert(problems):
            icp.set_str(ALERT_KEY, json.dumps({"keys": keys, "sent": fields.Datetime.to_string(now)}))

    @api.model
    def _send_alert(self, problems):
        admin = self.env.ref("base.user_admin", raise_if_not_found=False)
        email = admin and admin.sudo().partner_id.email
        for item in problems:
            _logger.warning("Token con problemas. %s: %s", item["name"], item["text"])
        if not email:
            _logger.warning("No se avisó de los tokens: el Administrador no tiene correo.")
            return False
        self.env["mail.mail"].sudo().create({
            "subject": "[GenioLibre] Hay conexiones de redes por arreglar",
            "email_to": email, "auto_delete": False,
            "body_html": Markup("<p>Estas conexiones necesitan que las revises:</p><ul>%s</ul>") % Markup().join(
                Markup("<li><strong>%s:</strong> %s</li>") % (item["name"], item["text"]) for item in problems),
        }).send()
        return True


class GlTokenCheck(models.TransientModel):
    _name = "gl.token.check"
    _description = "Resultado de revisar los tokens"

    result = fields.Html("Resultado", readonly=True)

    @api.model
    def _from_results(self, results):
        rows = Markup().join(
            Markup("<tr><td>%s</td><td><strong>%s</strong></td><td>%s</td></tr>") % (
                "❌" if not item["ok"] else "⚠️" if item["key"].endswith(":unknown") else "✅", item["name"], item["text"])
            for item in sorted(results, key=lambda item: item["ok"]))
        return self.create({"result": Markup("<table class='table table-sm'><tbody>%s</tbody></table>") % rows
                            if results else Markup("<p>No hay redes conectadas.</p>")})
