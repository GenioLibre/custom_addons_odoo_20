# -*- coding: utf-8 -*-
from google.ads.googleads.client import GoogleAdsClient

from odoo import models, fields, api
from odoo.exceptions import ValidationError

from .project_marketing import _get_meta_marketing_access_token, _meta_error_text, _meta_request_all


class red_social_reporte(models.Model):
    _name = 'red.social_reporte'
    _description = 'Redes Sociales para reporte'
    name = fields.Char(string='Nombre', required=True)

    @api.model
    def _auto_init(self):
        """Crear redes sociales por defecto si faltan"""
        res = super()._auto_init()

        redes_por_defecto = [
            'Facebook',
            'MetaAds',
            'Instagram',
            'LinkedIn',
            'TikTok',
            'GoogleAds',
        ]

        # Buscar nombres ya existentes (case insensitive por si acaso)
        existentes = self.search([]).mapped('name')
        existentes = [nombre.strip().lower() for nombre in existentes]

        redes_a_crear = [{
            'name': nombre
        } for nombre in redes_por_defecto if nombre.lower() not in existentes]

        if redes_a_crear:
            self.create(redes_a_crear)

        return res


class GoogleAdCampaign(models.Model):
    _name = 'google.ad.campaigns'
    _description = 'Google Ad Campaigns'
    _campaign_id_project_unique = models.Constraint(
        "unique(campaign_id, project_id)",
        "La campaña ya existe en este proyecto.",
    )

    name = fields.Char('Nombre')
    campaign_id = fields.Char('ID de Campaña', required=True)
    account_id = fields.Char('ID Cuenta Google Ads')
    project_id = fields.Many2one('project.project', string='Proyecto')


class FacebookAdCampaigns(models.Model):
    _name = 'facebook.ad.campaigns'
    _description = 'Facebook Ad Campaigns'
    _campaign_id_project_unique = models.Constraint(
        "unique(campaign_id, project_id)",
        "La campaña ya existe en este proyecto.",
    )

    name = fields.Char('Nombre')
    campaign_id = fields.Char('ID de Campaña', required=True)
    account_id = fields.Char('ID Cuenta Publicitaria')
    project_id = fields.Many2one('project.project', string='Proyecto', required=False, ondelete='cascade')


class project_project(models.Model):
    _inherit = "project.project"
    partner_id = fields.Many2one('res.partner')
    plan_descripcion = fields.Char(string="Plan", tracking=True)
    plan_post = fields.Integer(string="Número de Posts", tracking=True)
    plan_historia = fields.Integer(string="Número de Historias", tracking=True)
    plan_reel = fields.Integer(string="Número de Reels", tracking=True)

    post_progress = fields.Char(string="Posts Publicados", compute="_compute_publication_counts", store=False)
    historia_progress = fields.Char(string="Historias Publicadas", compute="_compute_publication_counts", store=False)
    reel_progress = fields.Char(string="Reels Publicados", compute="_compute_publication_counts", store=False)


    project_type = fields.Selection(selection=[
        ('marketing', 'Marketing'),
        ('web', 'Web'),
        ('branding', 'Branding'),
        ('onboarding', 'On Boarding'),
        ('otro', 'Otro')
    ], string='Tipo de Proyecto', required=True, default='marketing')
    partner_page_access_token = fields.Char(related="partner_id.facebook_page_access_token", groups="base.group_system")
    partner_facebook_page_id = fields.Char(related="partner_id.facebook_page_id")
    partner_instagram_page_id = fields.Char(related="partner_id.instagram_page_id")
    partner_tiktok_access_token = fields.Char(related="partner_id.tiktok_access_token", groups="base.group_system")

    partner_id_facebook_ad_account = fields.Char(related="partner_id.id_facebook_ad_account")
    facebook_ad_campaigns_ids = fields.One2many('facebook.ad.campaigns', 'project_id', string='Campañas de Facebook')

    partner_id_google_ads_account = fields.Char(related="partner_id.id_google_ads_account")
    google_ad_campaigns_ids = fields.One2many('google.ad.campaigns', 'project_id', string='Campañas de Google Ads')

    @api.depends('task_ids.post_estado', 'task_ids.tipo', 'plan_post', 'plan_historia', 'plan_reel')
    def _compute_publication_counts(self):
        counts = {}
        project_ids = [pid for pid in self._origin.ids if pid]
        if project_ids:
            groups = self.env['project.task']._read_group(
                [('project_id', 'in', project_ids), ('post_estado', '=', 'Publicado')],
                groupby=['project_id', 'tipo'],
                aggregates=['__count'],
            )
            counts = {(project.id, tipo): count for project, tipo, count in groups}

        for project in self:
            pid = project._origin.id
            post_count = counts.get((pid, 'feed'), 0)
            historia_count = counts.get((pid, 'video_stories'), 0)
            reel_count = counts.get((pid, 'video_reels'), 0)
            project.post_progress = f"{post_count} de {project.plan_post or 0} posts"
            project.historia_progress = f"{historia_count} de {project.plan_historia or 0} historias"
            project.reel_progress = f"{reel_count} de {project.plan_reel or 0} reels"

    @api.model_create_multi
    def create(self, vals_list):  # optimizado
        return super(project_project, self).create(vals_list)

    def write(self, vals):  # optimizado
        return super(project_project, self).write(vals)

    def fetch_campaigns(self):
        """Método del botón: ejecuta la descarga de campañas Google y Facebook
           pero solo si las redes están seleccionadas
        """
        self.ensure_one()

        FacebookCampaign = self.env['facebook.ad.campaigns'].sudo()

        if not self.partner_id_facebook_ad_account:
            FacebookCampaign.search([('project_id', '=', self.id)]).unlink()
        else:
            self.fetch_facebook_campaigns()

        # =========================
        # GOOGLE ADS
        # =========================
        GoogleCampaign = self.env['google.ad.campaigns'].sudo()

        if not self.partner_id_google_ads_account:
            GoogleCampaign.search([('project_id', '=', self.id)]).unlink()
        else:
            self.fetch_google_campaigns()

        return True

    def _sync_project_campaigns(self, model_name, campaigns_data):
        self.ensure_one()

        Campaign = self.env[model_name].sudo()
        existing_campaigns = Campaign.search([('project_id', '=', self.id)])
        existing_by_campaign_id = {record.campaign_id: record for record in existing_campaigns}
        incoming_ids = set()

        for campaign_vals in campaigns_data:
            campaign_id = campaign_vals['campaign_id']
            incoming_ids.add(campaign_id)
            existing_record = existing_by_campaign_id.get(campaign_id)

            if existing_record:
                existing_record.write(campaign_vals)
            else:
                Campaign.create(campaign_vals)

        campaigns_to_remove = existing_campaigns.filtered(lambda c: c.campaign_id not in incoming_ids)
        if campaigns_to_remove:
            campaigns_to_remove.unlink()

    def fetch_facebook_campaigns(self):
        self.ensure_one()

        if not self.partner_id_facebook_ad_account:
            self.env['facebook.ad.campaigns'].sudo().search([('project_id', '=', self.id)]).unlink()
            return

        # Publicidad paga: siempre con el token del usuario del sistema de Meta.
        access_token = _get_meta_marketing_access_token(self.env)

        API_VERSION = self.env['ir.config_parameter'].sudo().get_str('gl_facebook.api_version')

        url = f"https://graph.facebook.com/{API_VERSION}/act_{self.partner_id_facebook_ad_account}/campaigns"
        params = {
            'access_token': access_token,
            'fields': 'name,id,start_time,stop_time',
            'effective_status': '["ACTIVE"]',
            'limit': 1000,
        }

        status, payload = _meta_request_all(url, params=params, timeout=30)
        if status != 200:
            raise ValidationError(f"Error al obtener campañas: {_meta_error_text(payload)}")

        campaigns = payload.get('data', [])
        campaigns_data = []
        for campaign in campaigns:
            campaigns_data.append({
                'name': campaign['name'],
                'campaign_id': campaign['id'],
                'account_id': self.partner_id_facebook_ad_account,
                'project_id': self.id,
            })

        self._sync_project_campaigns('facebook.ad.campaigns', campaigns_data)

    def fetch_google_campaigns(self):
        self.ensure_one()

        cfg = self.env['ir.config_parameter'].sudo()
        credenciales = {
            'developer_token': cfg.get_str('gl_google.developer_token'),
            'client_id': cfg.get_str('gl_google.client_id'),
            'client_secret': cfg.get_str('gl_google.client_secret'),
            'refresh_token': cfg.get_str('gl_google.refresh_token'),
            'login_customer_id': cfg.get_str('gl_google.login_customer_id'),
        }

        if not all(credenciales.values()):
            missing = ", ".join(k for k, v in credenciales.items() if not v)
            raise ValidationError(f"Faltan las siguientes credenciales en la configuración técnica: {missing}")

        account = self.partner_id_google_ads_account
        if not account:
            self.env['google.ad.campaigns'].sudo().search([('project_id', '=', self.id)]).unlink()
            return

        client = GoogleAdsClient.load_from_dict({
            **credenciales,
            'use_proto_plus': True,
        })
        service = client.get_service('GoogleAdsService')

        query = """
            SELECT
                campaign.id,
                campaign.name,
                campaign.status
            FROM campaign
            WHERE campaign.status = 'ENABLED'
        """

        response = service.search(customer_id=account, query=query)

        campaigns_data = []
        for row in response:
            campaigns_data.append({
                'campaign_id': str(row.campaign.id),
                'name': row.campaign.name,
                'account_id': account,
                'project_id': self.id,
            })

        self._sync_project_campaigns('google.ad.campaigns', campaigns_data)
