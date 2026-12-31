# -*- coding: utf-8 -*-
{
    'name': 'GenioLibre - Odoo SEO',
    'version': '20.0.1.8.6',
    'author': 'GenioLibre',
    'website': 'https://geniolibre.com',
    'summary': 'Auditoría SEO con IA local para webs WordPress.',
    'description': """
Odoo SEO
========
* Conecta cada WordPress mediante el plugin "GL SEO Connector" (REST + Application Password).
* Lee Google Search Console, GA4, Tag Manager y PageSpeed Insights (solo lectura).
* Rastrea cada web, aplica reglas SEO deterministas y usa una IA local
  (OpenAI-compatible: Ollama / vLLM) solo para redactar propuestas.
* Propuestas de cambio (títulos, metas Yoast, alt de imágenes, robots, llms.txt)
  con aprobación, aplicación, rollback y medición de impacto.
""",
    'application': True,
    'license': 'LGPL-3',
    'category': 'Marketing',
    'depends': ['base', 'base_setup', 'mail', 'web', 'website'],
    'external_dependencies': {'python': ['requests', 'google-auth']},
    'data': [
        'security/gl_seo_security.xml',
        'security/ir.access.csv',
        'data/ir_cron.xml',
        'views/gl_seo_website_views.xml',
        'views/gl_seo_page_views.xml',
        'views/gl_seo_audit_views.xml',
        'views/gl_seo_proposal_views.xml',
        'views/res_config_settings_views.xml',
        'views/gl_seo_menus.xml',
        'wizard/gl_seo_report_wizard_views.xml',
        'report/gl_seo_report.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'gl_seo/static/src/form_layout.js',
            'gl_seo/static/src/form_layout.scss',
            'gl_seo/static/src/copy_html.js',
            'gl_seo/static/src/issue_open.js',
        ],
    },
    'installable': True,
}
