# -*- coding: utf-8 -*-
"""Cliente para el plugin WordPress "GL SEO Connector" (namespace gl-seo/v1).

Autenticación: Application Password de un usuario administrador (Basic Auth).
"""
import requests


class WpError(Exception):
    pass


class WpClient:
    NAMESPACE = 'gl-seo/v1'

    def __init__(self, url, user, app_password, timeout=30, verify_ssl=True):
        self.url = (url or '').rstrip('/')
        self.session = requests.Session()
        self.session.auth = (user or '', (app_password or '').replace(' ', ''))
        self.session.headers['User-Agent'] = 'GL-SEO-Odoo/1.0'
        self.timeout = timeout
        self.verify = verify_ssl

    def _req(self, method, path, **kw):
        # ?rest_route= funciona aunque los permalinks estén desactivados
        url = '%s/?rest_route=/%s/%s' % (self.url, self.NAMESPACE, path.lstrip('/'))
        try:
            resp = self.session.request(method, url, timeout=self.timeout, verify=self.verify, **kw)
        except requests.RequestException as e:
            raise WpError('No se pudo conectar con %s: %s' % (self.url, e))
        if resp.status_code == 404:
            raise WpError('El plugin GL SEO Connector no está activo en %s.' % self.url)
        if resp.status_code in (401, 403):
            raise WpError('WordPress rechazó las credenciales (HTTP %s).' % resp.status_code)
        if resp.status_code >= 400:
            raise WpError('WordPress respondió HTTP %s: %s' % (resp.status_code, resp.text[:300]))
        return resp.json()

    # --------------------------------------------------------------- lectura
    def status(self):
        return self._req('GET', 'status')

    def list_posts(self, page=1, per_page=100):
        return self._req('GET', 'posts', params={'page': page, 'per_page': per_page})

    def list_media(self, page=1, per_page=100, missing_alt=False):
        return self._req('GET', 'media', params={
            'page': page, 'per_page': per_page, 'missing_alt': int(bool(missing_alt))})

    def get_robots(self):
        return self._req('GET', 'robots')

    def get_llms(self):
        return self._req('GET', 'llms')

    # ------------------------------------------------------------- escritura
    def update_post_seo(self, post_id, **values):
        """values: title, seo_title, meta_description, focus_keyword. Devuelve los anteriores."""
        return self._req('POST', 'posts/%s/seo' % int(post_id), json=values)

    def update_media(self, media_id, **values):
        """values: alt, title, caption. Devuelve los anteriores."""
        return self._req('POST', 'media/%s' % int(media_id), json=values)

    def set_robots(self, extra_rules=None, ai_policy=None):
        payload = {}
        if extra_rules is not None:
            payload['extra_rules'] = extra_rules
        if ai_policy is not None:
            payload['ai_policy'] = ai_policy
        return self._req('POST', 'robots', json=payload)

    def set_llms(self, content):
        return self._req('POST', 'llms', json={'content': content})
