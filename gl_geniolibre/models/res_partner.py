# -*- coding: utf-8 -*-:
import hashlib
import logging
import random
import secrets
import time
import requests
from urllib.parse import quote

from google.ads.googleads.client import GoogleAdsClient
from odoo import models, fields, api
from odoo.exceptions import ValidationError
from .res_config_settings import get_linkedin_api_version
from ..services.social_http import request_with_retries, response_error_message, sanitize_error_message

API_VERSION = None
HTTP_TIMEOUT = 30
TIKTOK_MARGIN_SECONDS = 15 * 60  # Se renueva un poco antes de vencer.
_logger = logging.getLogger(__name__)
# Solo administradores pueden leer los tokens; el código los usa con sudo().
TOKEN_GROUPS = "base.group_system"


class GoogleAdsAccount(models.Model):
    _name = 'google.ads.account'
    _description = 'Cuenta de Google Ads'

    name = fields.Char("Nombre")
    account_id = fields.Char("ID de Cuenta", required=True)


class FacebookAdAccount(models.Model):
    _name = 'facebook.ad.account'
    _description = 'Facebook Ad Account'

    name = fields.Char('Name')
    account_id = fields.Char('Account ID')


class LinkedInOrganization(models.Model):
    _name = 'linkedin.organization'
    _description = 'LinkedIn Organization'

    name = fields.Char('Nombre de la Organización')
    account_id = fields.Char('ID de la Organización')  # Solo el ID numérico (ej: "105978413")
    full_urn = fields.Char('URN Completo')  # Campo técnico: "urn:li:organization:105978413"


class Partner(models.Model):
    _inherit = "res.partner"

    def _register_hook(self):
        result = super()._register_hook()
        for field in self._fields.values():
            if field.type in ('date', 'datetime'):
                field.tracking = True
        return result
    credenciales = fields.One2many('gl.credentials', 'credenciales_id')
    code_verifier = fields.Char(readonly=True, copy=False, groups=TOKEN_GROUPS)
    code_challenge = fields.Char(readonly=True)
    monto = fields.Float(string="Monto a Cobrar", tracking=True)
    publicidad = fields.Float(string="Presupuesto Publicidad", tracking=True)
    moneda = fields.Many2one('res.currency', tracking=True)

    # Facebook
    id_facebook_ad_account = fields.Char(string="ID Cuenta Publicitaria", related='facebook_ad_account.account_id', readonly=True, store=True, )
    facebook_ad_account = fields.Many2one('facebook.ad.account', string='Cuenta publicitaria de Facebook')
    facebook_page_id = fields.Char(string="Facebook Page id", tracking=True)
    facebook_page_access_token = fields.Char(readonly=True, copy=False, groups=TOKEN_GROUPS)
    facebook_page_connected = fields.Boolean(
        string="Página de Facebook conectada", compute='_compute_social_connections', compute_sudo=True)
    social_metrics_scanned_at = fields.Datetime(
        string="Último escaneo de métricas", readonly=True, copy=False,
        help="Última vez que la tarea nocturna revisó las métricas de este cliente.")
    facebook_page_token_renewed_at = fields.Datetime(
        string="Token del sistema renovado", readonly=True, copy=False,
        help="Última vez que el token de la página se obtuvo con el usuario del sistema de Meta. "
             "Vacío: el cliente sigue con un token anterior.")
    facebook_page_token_error = fields.Char(string="Error al renovar el token", readonly=True, copy=False)
    instagram_page_id = fields.Char(readonly=True)

    # TikTok
    tiktok_auth_code = fields.Char(string="TikTok Auth Code", copy=False, groups=TOKEN_GROUPS)
    tiktok_access_token = fields.Char(string="TikTok Access Token", copy=False, groups=TOKEN_GROUPS)
    tiktok_refresh_token = fields.Char(string="TikTok Refresh Token", copy=False, groups=TOKEN_GROUPS)
    tiktok_connected = fields.Boolean(
        string="TikTok conectado", compute='_compute_social_connections', compute_sudo=True)
    tiktok_expires_in = fields.Integer()
    tiktok_refresh_expires_in = fields.Integer()
    tiktok_issued_at = fields.Integer()
    tiktok_nickname = fields.Char(string='TikTok Nickname')
    tiktok_username = fields.Char(string='TikTok Username')
    tiktok_avatar_url = fields.Char(string='TikTok Avatar URL')
    tiktok_avatar_proxy_url = fields.Char(string='TikTok Avatar Proxy URL', compute='_compute_tiktok_avatar_proxy_url')
    tiktok_open_id = fields.Char(string='TikTok Open ID')
    tiktok_oauth_state = fields.Char(copy=False, groups=TOKEN_GROUPS)
    tiktok_oauth_state_expiry = fields.Integer(copy=False)

    # Google Ads
    google_ads_account = fields.Many2one('google.ads.account', string='Cuenta de Google Ads')
    id_google_ads_account = fields.Char(string="ID Cuenta Google Ads", related='google_ads_account.account_id', readonly=True, store=True)

    # LinkeIn
    linkedin_organization = fields.Many2one('linkedin.organization', string='Organización de LinkedIn')
    id_linkedin_organization = fields.Char(string="ID Organización LinkedIn", related='linkedin_organization.account_id', readonly=True, store=True)

    @api.depends('facebook_page_access_token', 'tiktok_access_token')
    def _compute_social_connections(self):
        for rec in self:
            rec.facebook_page_connected = bool(rec.facebook_page_access_token)
            rec.tiktok_connected = bool(rec.tiktok_access_token)

    @api.depends('tiktok_avatar_url')
    def _compute_tiktok_avatar_proxy_url(self):
        base_url = self.env['ir.config_parameter'].sudo().get_str('web.base.url', '').rstrip('/')
        for rec in self:
            if rec.tiktok_avatar_url:
                proxy_path = "/gl_geniolibre/tiktok/image_proxy?url=%s" % quote(rec.tiktok_avatar_url, safe="")
                rec.tiktok_avatar_proxy_url = f"{base_url}{proxy_path}" if base_url else proxy_path
            else:
                rec.tiktok_avatar_proxy_url = False

    def _fetch_meta_system_page(self):
        """Datos de la página (token e Instagram) pedidos con el usuario del
        sistema de Meta. Nunca usa el token personal."""
        self.ensure_one()
        # project_marketing hereda modelos de este archivo: importarlo arriba rompería el orden de carga.
        from .project_marketing import _get_meta_marketing_access_token, _meta_error_text, _meta_request, _meta_request_all

        token = _get_meta_marketing_access_token(self.env)
        version = self.env['ir.config_parameter'].sudo().get_str('gl_facebook.api_version')
        if not version:
            raise ValidationError("No se configuró la versión del API de Meta/Facebook.")
        base_url = f'https://graph.facebook.com/{version}'
        page_id = self.facebook_page_id.strip()
        page_fields = 'access_token,instagram_business_account'

        # me/accounts es la vía documentada y además dice qué tareas tiene asignadas.
        status, payload = _meta_request_all(
            f'{base_url}/me/accounts',
            params={'fields': f'id,tasks,{page_fields}', 'limit': 100, 'access_token': token},
            timeout=HTTP_TIMEOUT,
        )
        page = {}
        if status == 200:
            page = next((p for p in payload['data'] if str(p.get('id')) == page_id), {})
        if not page.get('access_token'):
            status, page = _meta_request(
                'GET', f'{base_url}/{page_id}',
                params={'fields': page_fields, 'access_token': token}, timeout=HTTP_TIMEOUT,
            )
            if status != 200 or not page.get('access_token'):
                detail = f"\n\nMeta respondió: {sanitize_error_message(_meta_error_text(page))}" if page.get('error') else ""
                raise ValidationError(
                    f"El usuario del sistema de Meta no tiene acceso a la página {page_id} de {self.display_name}. "
                    "Asígnale la página en la configuración del negocio de Meta, con permisos de contenido "
                    f"y estadísticas, y vuelve a intentarlo.{detail}"
                )

        # Con un token sin estas tareas se perdería la publicación o las métricas.
        tasks = page.get('tasks')
        if tasks:
            missing = [
                label for task, label in (('CREATE_CONTENT', 'contenido'), ('ANALYZE', 'estadísticas'))
                if not any(t.endswith((task, 'FULL_CONTROL')) for t in tasks)
            ]
            if missing:
                raise ValidationError(
                    f"Al usuario del sistema de Meta le falta permiso de {' y '.join(missing)} "
                    f"en la página {page_id} de {self.display_name}. Agrégalo en la configuración del negocio de Meta."
                )
        return page

    def _refresh_meta_page_token(self):
        """Guarda el token de página del usuario del sistema. Si falla, el token anterior no se toca."""
        self.ensure_one()
        page = self._fetch_meta_system_page()
        instagram_id = (page.get('instagram_business_account') or {}).get('id')
        if instagram_id and instagram_id != self.instagram_page_id:
            self.write({'instagram_page_id': instagram_id})
        # El token sirve para Facebook, así que se guarda igual y solo se avisa.
        instagram_lost = self.instagram_page_id and not instagram_id
        self.sudo().write({
            'facebook_page_access_token': page['access_token'],
            'facebook_page_token_renewed_at': fields.Datetime.now(),
            'facebook_page_token_error': instagram_lost and (
                "La página de Facebook ya no tiene Instagram vinculado. "
                "Vincúlalo otra vez en la configuración de la página en Meta y pulsa 'Actualizar Datos'."
            ),
        })

    def facebook_obtener_datos(self):
        self.ensure_one()
        if not self.facebook_page_id:
            return
        # Las cuentas publicitarias vienen solo del usuario del sistema de Meta.
        try:
            with self.env.cr.savepoint():
                self.env['facebook.ad.account']._sync_from_meta()
        except (ValidationError, requests.exceptions.RequestException, ValueError, TypeError, KeyError) as e:
            _logger.warning("No se pudieron actualizar las cuentas publicitarias: %s", sanitize_error_message(e))
        self._refresh_meta_page_token()

    @api.model
    def _cron_refresh_meta_page_tokens(self):
        """Renueva cada día los tokens de página ya obtenidos con el usuario del
        sistema. Los clientes con token anterior solo cambian con el botón."""
        partners = self.sudo().search([
            ('facebook_page_token_renewed_at', '!=', False), ('facebook_page_id', '!=', False),
        ])
        for partner in partners:
            try:
                with self.env.cr.savepoint():
                    partner._refresh_meta_page_token()
            except (ValidationError, ValueError, TypeError, KeyError, AttributeError) as e:
                error = sanitize_error_message(e)
                partner.facebook_page_token_error = error
                _logger.warning("Token de página del cliente %s no renovado: %s", partner.id, error)
        return True

    def tiktok_get_auth_code(self):
        self.ensure_one()
        parametros = self.env['ir.config_parameter'].sudo()
        tiktok_client = parametros.get_str('tiktok_key')
        tiktok_secret = parametros.get_str('tiktok_secret')
        tiktok_redirect = parametros.get_str('tiktok_redirect')
        if not tiktok_client or not tiktok_secret:
            raise ValidationError("No se configuraron las claves de de TikTok")

        # Usage example:
        codigos = generate_code_challenge()
        oauth_state = secrets.token_urlsafe(24)
        self.sudo().write({
            'code_verifier': codigos[0],
            'code_challenge': codigos[1],
            'tiktok_oauth_state': oauth_state,
            'tiktok_oauth_state_expiry': int(time.time()) + 600,
        })

        def get_auth_url():
            """ Return the URL to start OAuth flow """
            self.ensure_one()
            base_url = "https://www.tiktok.com/v2/auth/authorize/"
            params = {
                'client_key': tiktok_client,
                'response_type': 'code',
                'scope': 'user.info.basic,video.upload,video.publish,video.list,user.info.stats,user.info.profile',
                'redirect_uri': tiktok_redirect,
                'state': f"{self.id}:{oauth_state}",
                'code_challenge': self.code_challenge,
                'code_challenge_method': 'S256',
                'force_web': 'true'
            }

            auth_url = base_url + "?" + "&".join([f"{k}={v}" for k, v in params.items()])
            return auth_url

        auth_url = get_auth_url()
        return {
            'type': 'ir.actions.act_url',
            'url': auth_url,
            'target': 'new',
        }


    def tiktok_renew_token(self):
        """Botón y tarea diaria: token nuevo y, con él, nombre y foto al día (el enlace de la foto vence)."""
        self.ensure_one()
        problem = self.sudo()._tiktok_renew()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'message': f"Token renovado, pero TikTok no dio el nombre ni la foto: {problem}" if problem
                else "Token, nombre y foto actualizados",
                'type': 'warning' if problem else 'success',
                'sticky': bool(problem),
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            }
        }

    def _tiktok_renew(self):
        """Cambia el token por uno nuevo. Devuelve el problema al pedir el perfil, si lo hubo."""
        self.ensure_one()
        parametros = self.env['ir.config_parameter'].sudo()
        try:
            response = requests.post(
                "https://open.tiktokapis.com/v2/oauth/token/",
                headers={"Content-Type": "application/x-www-form-urlencoded", "Cache-Control": "no-cache"},
                data={
                    "client_key": parametros.get_str('tiktok_key'),
                    "client_secret": parametros.get_str('tiktok_secret'),
                    "grant_type": "refresh_token",
                    "refresh_token": self.tiktok_refresh_token,
                }, timeout=HTTP_TIMEOUT)
            data = response.json()
        except (requests.exceptions.RequestException, ValueError) as err:
            raise ValidationError(f"No se pudo renovar el token de TikTok: {sanitize_error_message(err)}") from err
        if response.status_code != 200 or not data.get('access_token'):
            raise ValidationError(
                "TikTok rechazó la renovación del token: %s. Vuelve a conectar la cuenta."
                % (data.get('error_description') or data.get('error') or response.status_code))
        self.write({
            'tiktok_access_token': data['access_token'],
            'tiktok_expires_in': data.get('expires_in'),
            'tiktok_refresh_expires_in': data.get('refresh_expires_in'),
            'tiktok_refresh_token': data.get('refresh_token') or self.tiktok_refresh_token,
            'tiktok_issued_at': int(time.time()),
        })
        return self._tiktok_update_profile()[1]

    def _tiktok_update_profile(self):
        """Guarda nombre y foto. Devuelve (estado HTTP, problema)."""
        self.ensure_one()
        try:
            response = request_with_retries(
                "GET", "https://open.tiktokapis.com/v2/user/info/",
                headers={"Authorization": f"Bearer {self.tiktok_access_token}"},
                params={"fields": "open_id,avatar_url,display_name"}, timeout=HTTP_TIMEOUT)
            if response.status_code != 200:
                return response.status_code, response_error_message(response)
            user = (response.json().get("data") or {}).get("user") or {}
        except (requests.exceptions.RequestException, ValueError, AttributeError) as err:
            return 0, sanitize_error_message(err)
        vals = {"tiktok_nickname": user.get("display_name"), "tiktok_avatar_url": user.get("avatar_url")}
        self.write({name: value for name, value in vals.items() if value and value != self[name]})
        return 200, "" if user.get("avatar_url") else "la respuesta llegó sin foto"

    def _tiktok_fresh_token(self, check=False):
        """Token listo para usar: si ya venció, lo renueva antes. Con `check` además pregunta a TikTok si lo acepta.

        Llamar fuera de un savepoint: si se deshace la renovación, se pierde el token nuevo."""
        partner = (self._origin or self).sudo()
        if not partner.tiktok_access_token or not partner.tiktok_refresh_token:
            return partner.tiktok_access_token
        if time.time() >= partner.tiktok_issued_at + partner.tiktok_expires_in - TIKTOK_MARGIN_SECONDS:
            partner._tiktok_renew()
        elif check and partner._tiktok_update_profile()[0] == 401:
            partner._tiktok_renew()
        return partner.tiktok_access_token

    def _get_google_ads_client(self):
        config_param = self.env["ir.config_parameter"].sudo()
        config = {
            "developer_token": config_param.get_str("gl_google.developer_token"),
            "client_id": config_param.get_str("gl_google.client_id"),
            "client_secret": config_param.get_str("gl_google.client_secret"),
            "refresh_token": config_param.get_str("gl_google.refresh_token"),
            "login_customer_id": config_param.get_str("gl_google.login_customer_id"),  # ← ahora dinámico
            "use_proto_plus": True,
        }
        try:
            return GoogleAdsClient.load_from_dict(config)
        except ValueError as err:
            raise ValidationError(f"Revisa la configuración de Google Ads en Ajustes: {err}") from err

    def google_obtener_datos(self):
        client = self._get_google_ads_client()
        ga_service = client.get_service("GoogleAdsService")

        query = """
                    SELECT
                        customer_client.client_customer,
                        customer_client.descriptive_name,
                        customer_client.level,
                        customer_client.status
                    FROM customer_client
                    WHERE customer_client.level = 1
                      AND customer_client.status = 'ENABLED'
                """

        login_customer_id = self.env["ir.config_parameter"].sudo().get_str("gl_google.login_customer_id")
        response = ga_service.search(customer_id=login_customer_id, query=query)

        account_model = self.env["google.ads.account"].sudo()
        api_ids = []
        for row in response:
            customer = row.customer_client
            customer_id = customer.client_customer.split("/")[-1]
            name = customer.descriptive_name
            api_ids.append(customer_id)
            existing = account_model.search([
                ("account_id", "=", customer_id)
            ], limit=1)
            if existing:
                if existing.name != (name or f"Cuenta {customer_id}"):
                    existing.write({
                        "name": name or f"Cuenta {customer_id}",
                    })
            else:
                account_model.create({
                    "name": name or f"Cuenta {customer_id}",
                    "account_id": customer_id,
                })
        # opcional: limpiar obsoletas
        # account_model.search([('account_id', 'not in', api_ids)]).unlink()

    def update_linkedin_organizations(self):
        """Actualiza las organizaciones de LinkedIn desde la API"""
        LinkedInOrg = self.env['linkedin.organization'].sudo()
        access_token = self.env['ir.config_parameter'].sudo().get_str('linkedin.access_token')

        def _get_linkedin_org_name(org_id, headers):
            """Obtiene el nombre de la organización con manejo robusto de respuestas"""
            url = f"https://api.linkedin.com/rest/organizations/{org_id}"
            try:
                response = requests.get(url, headers=headers, timeout=10)
                response.raise_for_status()  # Lanza excepción para códigos 4XX/5XX

                data = response.json()
                # Extraer nombre de la estructura estándar
                localized_name = data.get('localizedName')
                vanity_name = data.get('vanityName')

                if localized_name:
                    return localized_name
                if vanity_name:
                    return vanity_name
                if data.get('name'):
                    return data['name']
                if data.get('website'):
                    from urllib.parse import urlparse
                    domain = urlparse(data['website']).netloc
                    if domain:
                        return domain.split('.')[0].capitalize()

                # Opción 4: ID como último recurso
                return f"Organización {org_id}"

            except requests.exceptions.RequestException:
                return f"Organización {org_id}"

        ######################### Validaciones #################################

        if not access_token:
            raise ValidationError("Token de acceso de LinkedIn no configurado. Por favor configure el parámetro 'linkedin_access_token' en Ajustes Técnicos.")

        headers = {
            "Authorization": f"Bearer {access_token}",
            "X-Restli-Protocol-Version": "2.0.0",
            "Content-Type": "application/json",
            "LinkedIn-Version": get_linkedin_api_version(self.env)
        }

        ######################### Lógica Principal #################################

        # 1. Obtener organizaciones donde el usuario es ADMINISTRADOR
        base_url = "https://api.linkedin.com/rest/organizationAcls"
        params = {
            "q": "roleAssignee",
            "role": "ADMINISTRATOR",
            "state": "APPROVED",
            "start": 0,
            "count": 100
        }

        try:
            # Primera solicitud para obtener datos iniciales
            response = requests.get(base_url, headers=headers, params=params, timeout=15)
            # Manejo específico del error 426
            if response.status_code == 426:
                raise ValidationError("""
                    Verifique que estos encabezados estén presentes en la solicitud.
                """)

            response.raise_for_status()
            orgs_data = response.json()

            # Manejo de paginación (si existe)
            elements = orgs_data.get('elements', [])
            while orgs_data.get('paging', {}).get('links', []):
                next_url = next((link['href'] for link in orgs_data['paging']['links'] if link['rel'] == 'next'), None)
                if not next_url:
                    break

                response = requests.get(next_url, headers=headers, timeout=15)
                response.raise_for_status()
                orgs_data = response.json()
                elements.extend(orgs_data.get('elements', []))

        except requests.exceptions.RequestException as e:
            error_msg = f"Error en API de LinkedIn: {str(e)}"
            raise ValidationError(error_msg)

        api_org_ids = []

        # 3. Crear nuevos registros
        created_count = 0
        for org in elements:
            org_urn = org.get('organization', '')
            if not org_urn:
                continue

            org_id = org_urn.split(':')[-1]

            # Obtener nombre de la organización
            org_name = _get_linkedin_org_name(org_id, headers)
            # Crear registro con manejo de errores
            try:
                api_org_ids.append(org_id)
                vals = {
                    'name': org_name,
                    'account_id': org_id,
                    'full_urn': org_urn,
                }
                existing = LinkedInOrg.search([('account_id', '=', org_id)], limit=1)
                if existing:
                    existing.write(vals)
                else:
                    LinkedInOrg.create(vals)
                created_count += 1
            except (ValidationError, ValueError, TypeError) as e:
                raise ValidationError(f"Error al crear organización {org_id}: {str(e)}")
                continue
        # opcional: limpiar obsoletas
        # if api_org_ids:
        #     LinkedInOrg.search([('account_id', 'not in', api_org_ids)]).unlink()

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Éxito' if created_count else 'Advertencia',
                'message': f'Se actualizaron {created_count} organizaciones de LinkedIn' if created_count else 'No se encontraron organizaciones para actualizar',
                'sticky': False,
                'type': 'success' if created_count else 'warning',
            }
        }


def generate_random_string(length):
    characters = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~'
    return ''.join(random.choice(characters) for _ in range(length))


def generate_code_challenge():
    code_verifier = generate_random_string(60)
    sha256_hash = hashlib.sha256(code_verifier.encode('utf-8')).digest()
    code_challenge = sha256_hash.hex()  # Convert to hex string
    return code_verifier, code_challenge
