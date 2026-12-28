# -*- coding: utf-8 -*-
"""Lectura de Google Search Console, GA4, Tag Manager y PageSpeed Insights.

Usa UNA cuenta de servicio (JSON) con permisos de solo lectura:
* Search Console: añadir el email de la cuenta como usuario "Restringido".
* GA4: añadir el email como "Lector" en la propiedad.
* Tag Manager: añadir el email con permiso "Lectura" en el contenedor.
PageSpeed Insights usa una API key simple.
"""
import json
from urllib.parse import quote

import requests

try:
    from google.oauth2 import service_account
    from google.auth.exceptions import GoogleAuthError
    from google.auth.transport.requests import AuthorizedSession
except ImportError:  # pragma: no cover - dependencia externa declarada en el manifest
    service_account = None
    AuthorizedSession = None
    GoogleAuthError = Exception

SCOPES = [
    'https://www.googleapis.com/auth/webmasters.readonly',
    'https://www.googleapis.com/auth/analytics.readonly',
    'https://www.googleapis.com/auth/tagmanager.readonly',
]


class GoogleError(Exception):
    pass


class GoogleClient:
    def __init__(self, service_account_json=None, psi_api_key=None, timeout=60):
        self.timeout = timeout
        self.psi_api_key = psi_api_key
        self.session = None
        self.email = ''
        if service_account_json:
            if service_account is None:
                raise GoogleError('Falta la librería python "google-auth" en el servidor.')
            try:
                info = json.loads(service_account_json)
            except ValueError:
                raise GoogleError('El JSON de la cuenta de servicio no es válido.')
            try:
                creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
            except (ValueError, KeyError) as e:
                raise GoogleError('El JSON no es de una cuenta de servicio válida: %s' % e)
            self.session = AuthorizedSession(creds)
            self.email = info.get('client_email') or ''

    def _need_session(self):
        if not self.session:
            raise GoogleError('Configura el JSON de la cuenta de servicio de Google en Ajustes > SEO.')

    @staticmethod
    def _call(method, url, **kwargs):
        """Errores de credenciales o de red como GoogleError, para que la auditoría siga sin Google."""
        try:
            return method(url, **kwargs)
        except GoogleAuthError as e:
            detail = str(e)
            if 'account not found' in detail or 'invalid_grant' in detail:
                detail = ('Google no reconoce la cuenta de servicio del JSON (%s). Comprueba que el JSON pegado '
                          'en Ajustes > SEO es de una cuenta y una clave que siguen existiendo en Google Cloud; '
                          'si no, crea una clave nueva y pégala.' % detail[:150])
            raise GoogleError(detail)
        except requests.RequestException as e:
            raise GoogleError('No se pudo conectar con Google: %s' % e)

    def _post(self, url, payload):
        self._need_session()
        resp = self._call(self.session.post, url, json=payload, timeout=self.timeout)
        if resp.status_code >= 400:
            raise GoogleError('Google HTTP %s: %s' % (resp.status_code, resp.text[:300]))
        return resp.json()

    def _get(self, url, params=None):
        self._need_session()
        resp = self._call(self.session.get, url, params=params, timeout=self.timeout)
        if resp.status_code >= 400:
            raise GoogleError('Google HTTP %s: %s' % (resp.status_code, resp.text[:300]))
        return resp.json()

    # --------------------------------------------------------- Search Console
    def gsc_query(self, site_url, start_date, end_date, dimensions=None, row_limit=1000, filters=None):
        url = 'https://searchconsole.googleapis.com/webmasters/v3/sites/%s/searchAnalytics/query' % quote(
            site_url, safe='')
        payload = {
            'startDate': str(start_date),
            'endDate': str(end_date),
            'dimensions': dimensions or [],
            'rowLimit': row_limit,
        }
        if filters:
            payload['dimensionFilterGroups'] = [{'filters': filters}]
        return self._post(url, payload).get('rows') or []

    def gsc_totals(self, site_url, start_date, end_date):
        rows = self.gsc_query(site_url, start_date, end_date)
        if not rows:
            return {'clicks': 0, 'impressions': 0, 'ctr': 0.0, 'position': 0.0}
        r = rows[0]
        return {k: r.get(k, 0) for k in ('clicks', 'impressions', 'ctr', 'position')}

    def gsc_by_page(self, site_url, start_date, end_date):
        rows = self.gsc_query(site_url, start_date, end_date, dimensions=['page'], row_limit=5000)
        return {r['keys'][0]: r for r in rows}

    def gsc_top_queries(self, site_url, start_date, end_date, page_url=None, limit=10):
        filters = [{'dimension': 'page', 'operator': 'equals', 'expression': page_url}] if page_url else None
        rows = self.gsc_query(site_url, start_date, end_date, dimensions=['query'], row_limit=limit,
                              filters=filters)
        return [{'query': r['keys'][0], 'clicks': r.get('clicks'), 'impressions': r.get('impressions'),
                 'position': round(r.get('position', 0), 1)} for r in rows]

    # -------------------------------------------------------------------- GA4
    def ga4_totals(self, property_id, start_date, end_date):
        url = 'https://analyticsdata.googleapis.com/v1beta/properties/%s:runReport' % property_id
        payload = {
            'dateRanges': [{'startDate': str(start_date), 'endDate': str(end_date)}],
            'metrics': [{'name': 'sessions'}, {'name': 'engagedSessions'}, {'name': 'conversions'}],
            'dimensionFilter': {'filter': {'fieldName': 'sessionDefaultChannelGroup',
                                           'stringFilter': {'value': 'Organic Search'}}},
            'dimensions': [{'name': 'sessionDefaultChannelGroup'}],
        }
        rows = self._post(url, payload).get('rows') or []
        if not rows:
            return {'organic_sessions': 0, 'organic_engaged': 0, 'organic_conversions': 0}
        vals = [float(m.get('value') or 0) for m in rows[0].get('metricValues', [])]
        return {'organic_sessions': vals[0], 'organic_engaged': vals[1], 'organic_conversions': vals[2]}

    # ------------------------------------------------------------ Tag Manager
    def gtm_live_tags(self, account_id, container_id):
        url = 'https://tagmanager.googleapis.com/tagmanager/v2/accounts/%s/containers/%s/versions:live' % (
            account_id, container_id)
        data = self._get(url)
        return [{'name': t.get('name'), 'type': t.get('type')} for t in data.get('tag') or []]

    # ------------------------------------------------------ PageSpeed Insights
    def gsc_sites(self):
        """Propiedades de Search Console a las que tiene acceso la cuenta de servicio."""
        data = self._get('https://www.googleapis.com/webmasters/v3/sites')
        return [s.get('siteUrl') for s in data.get('siteEntry') or [] if s.get('siteUrl')]

    def check_psi_key(self):
        """Prueba la API key de PageSpeed con una página pequeña. Devuelve la nota de rendimiento."""
        if not self.psi_api_key:
            raise GoogleError('No hay API key de PageSpeed (sin key funciona, pero con muy pocas consultas).')
        res = self.pagespeed('https://example.com/')
        return res.get('performance')

    def pagespeed(self, url, strategy='mobile'):
        params = {'url': url, 'strategy': strategy, 'category': 'performance'}
        if self.psi_api_key:
            params['key'] = self.psi_api_key
        resp = requests.get('https://www.googleapis.com/pagespeedonline/v5/runPagespeed',
                            params=params, timeout=120)
        if resp.status_code >= 400:
            raise GoogleError('PageSpeed HTTP %s: %s' % (resp.status_code, resp.text[:300]))
        data = resp.json()
        field = (data.get('loadingExperience') or {}).get('metrics') or {}
        perf = (((data.get('lighthouseResult') or {}).get('categories') or {}).get('performance') or {})

        def p75(key):
            return (field.get(key) or {}).get('percentile')

        cls = p75('CUMULATIVE_LAYOUT_SHIFT_SCORE')
        return {
            'performance': round((perf.get('score') or 0) * 100),
            'lcp_ms': p75('LARGEST_CONTENTFUL_PAINT_MS'),
            'inp_ms': p75('INTERACTION_TO_NEXT_PAINT'),
            'cls': (cls / 100.0) if cls is not None else None,
        }
