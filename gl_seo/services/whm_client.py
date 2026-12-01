# -*- coding: utf-8 -*-
"""Cliente mínimo para WHM API 1 y UAPI (vía WHM).

Autenticación: header ``Authorization: whm <usuario>:<api_token>``.
Docs: https://api.docs.cpanel.net/whm/introduction
"""
import logging

import requests

_logger = logging.getLogger(__name__)


class WhmError(Exception):
    pass


class WhmClient:
    def __init__(self, host, user, token, port=2087, verify_ssl=True, timeout=30):
        host = (host or '').strip().rstrip('/')
        if host.startswith('http'):
            host = host.split('://', 1)[1]
        self.base = 'https://%s:%s' % (host.split(':')[0], port)
        self.session = requests.Session()
        self.session.headers['Authorization'] = 'whm %s:%s' % (user, token)
        self.verify = verify_ssl
        self.timeout = timeout

    def _call(self, function, **params):
        params['api.version'] = 1
        url = '%s/json-api/%s' % (self.base, function)
        resp = self.session.get(url, params=params, timeout=self.timeout, verify=self.verify)
        if resp.status_code in (401, 403):
            raise WhmError('WHM rechazó el token (HTTP %s).' % resp.status_code)
        resp.raise_for_status()
        data = resp.json()
        meta = data.get('metadata') or {}
        if meta.get('result') != 1:
            raise WhmError(meta.get('reason') or 'Error desconocido en WHM')
        return data.get('data') or {}

    def uapi(self, cpanel_user, module, function, **params):
        """Ejecuta una función UAPI como el usuario cPanel indicado."""
        params.update({
            'cpanel.user': cpanel_user,
            'cpanel.module': module,
            'cpanel.function': function,
        })
        data = self._call('uapi_cpanel', **params)
        result = (data.get('uapi') or {})
        if result.get('errors'):
            raise WhmError('; '.join(result['errors']))
        return result.get('data')

    # ---------------------------------------------------------------- helpers
    def version(self):
        return self._call('version').get('version')

    def list_accounts(self):
        return self._call('listaccts').get('acct') or []

    def domains_data(self, cpanel_user):
        """Dominios del usuario con su document root."""
        data = self.uapi(cpanel_user, 'DomainInfo', 'domains_data', format='hash') or {}
        out = []
        main = data.get('main_domain')
        if main:
            out.append(main)
        out += data.get('addon_domains') or []
        out += data.get('sub_domains') or []
        return [d for d in out if d.get('domain') and d.get('documentroot')]

    def has_wordpress(self, cpanel_user, docroot):
        try:
            res = self.uapi(cpanel_user, 'Fileman', 'get_file_information',
                            path='%s/wp-config.php' % docroot.rstrip('/'))
            return bool(res)
        except WhmError:
            return False
        except requests.RequestException as e:
            _logger.warning('WHM: error comprobando WordPress en %s: %s', docroot, e)
            return False
