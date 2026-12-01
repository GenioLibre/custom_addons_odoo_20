# -*- coding: utf-8 -*-
import logging

import requests

from odoo import fields, models
from odoo.exceptions import UserError

from ..services.whm_client import WhmClient, WhmError

_logger = logging.getLogger(__name__)
MANAGER = 'gl_seo.group_gl_seo_manager'


class GlSeoServer(models.Model):
    _name = 'gl.seo.server'
    _description = 'Servidor WHM'
    _inherit = ['mail.thread']

    name = fields.Char(required=True, tracking=True)
    host = fields.Char(string='Host', required=True, help='Ej: server1.midominio.com')
    port = fields.Integer(default=2087)
    whm_user = fields.Char(string='Usuario WHM', default='root', required=True, groups=MANAGER)
    api_token = fields.Char(string='API Token', groups=MANAGER, copy=False)
    verify_ssl = fields.Boolean(string='Verificar SSL', default=True)
    state = fields.Selection([('draft', 'Sin probar'), ('ok', 'Conectado'), ('error', 'Error')],
                             default='draft', tracking=True)
    whm_version = fields.Char(readonly=True)
    last_sync = fields.Datetime(readonly=True)
    last_error = fields.Text(readonly=True)
    account_ids = fields.One2many('gl.seo.account', 'server_id', string='Cuentas cPanel')
    website_ids = fields.One2many('gl.seo.website', 'server_id', string='Webs')
    account_count = fields.Integer(compute='_compute_counts')
    website_count = fields.Integer(compute='_compute_counts')

    def _compute_counts(self):
        for rec in self:
            rec.account_count = len(rec.account_ids)
            rec.website_count = len(rec.website_ids)

    def _client(self):
        self.ensure_one()
        srv = self.sudo()
        if not srv.api_token:
            raise UserError(self.env._('Falta el API token de WHM.'))
        return WhmClient(srv.host, srv.whm_user, srv.api_token, port=srv.port, verify_ssl=srv.verify_ssl)

    def action_test_connection(self):
        for rec in self:
            try:
                rec.whm_version = rec._client().version()
                rec.write({'state': 'ok', 'last_error': False})
            except (WhmError, requests.RequestException) as e:
                rec.write({'state': 'error', 'last_error': str(e)})
                raise UserError(str(e))
        return True

    def action_sync_accounts(self):
        """Lee las cuentas cPanel y detecta qué dominios tienen WordPress."""
        Account = self.env['gl.seo.account']
        Website = self.env['gl.seo.website']
        for rec in self:
            try:
                client = rec._client()
                accounts = client.list_accounts()
            except (WhmError, requests.RequestException) as e:
                rec.write({'state': 'error', 'last_error': str(e)})
                raise UserError(str(e))
            for acc in accounts:
                account = Account.search([('server_id', '=', rec.id), ('cpanel_user', '=', acc['user'])], limit=1)
                vals = {
                    'server_id': rec.id,
                    'cpanel_user': acc['user'],
                    'main_domain': acc.get('domain'),
                    'suspended': bool(int(acc.get('suspended') or 0)),
                }
                if account:
                    account.write(vals)
                else:
                    account = Account.create(vals)
                if account.suspended:
                    continue
                try:
                    domains = client.domains_data(acc['user'])
                except (WhmError, requests.RequestException) as e:
                    _logger.warning('GL SEO: no se pudieron leer dominios de %s: %s', acc['user'], e)
                    continue
                for dom in domains:
                    if not client.has_wordpress(acc['user'], dom['documentroot']):
                        continue
                    url = 'https://%s' % dom['domain']
                    if not Website.with_context(active_test=False).search([('url', '=', url)], limit=1):
                        Website.create({
                            'name': dom['domain'],
                            'url': url,
                            'server_id': rec.id,
                            'account_id': account.id,
                            'document_root': dom['documentroot'],
                        })
            rec.write({'state': 'ok', 'last_sync': fields.Datetime.now(), 'last_error': False})
        return True

    def action_view_websites(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': self.env._('Webs'), 'res_model': 'gl.seo.website',
            'view_mode': 'list,form', 'domain': [('server_id', '=', self.id)],
            'context': {'default_server_id': self.id},
        }


class GlSeoAccount(models.Model):
    _name = 'gl.seo.account'
    _description = 'Cuenta cPanel'
    _rec_name = 'cpanel_user'

    server_id = fields.Many2one('gl.seo.server', required=True, ondelete='cascade', index=True)
    cpanel_user = fields.Char(string='Usuario cPanel', required=True)
    main_domain = fields.Char(string='Dominio principal')
    suspended = fields.Boolean(string='Suspendida')
    website_ids = fields.One2many('gl.seo.website', 'account_id', string='Webs')

    _user_server_uniq = models.Constraint('UNIQUE(server_id, cpanel_user)', 'La cuenta ya existe en este servidor.')
