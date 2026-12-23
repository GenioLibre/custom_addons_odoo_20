# -*- coding: utf-8 -*-
{
    "name": "GenioLibre - Branding Lite (Website)",
    "version": "20.0.1.0.0",
    "author": "GenioLibre",
    "summary": "Quita \"Powered by Odoo - Create a free website\" del sitio web",
    "website": "https://geniolibre.com",
    "application": False,
    "installable": True,
    "auto_install": True,
    "license": "LGPL-3",
    "category": "Customizations",
    "depends": ["gl_branding_lite", "website"],
    "data": [
        "views/website_templates.xml",
    ],
}
