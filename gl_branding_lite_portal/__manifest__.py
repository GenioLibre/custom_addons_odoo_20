# -*- coding: utf-8 -*-
{
    "name": "GenioLibre - Branding Lite (Portal)",
    "version": "20.0.1.0.0",
    "author": "GenioLibre",
    "summary": "Quita \"Powered by Odoo\" del portal de clientes",
    "website": "https://geniolibre.com",
    "application": False,
    "installable": True,
    "auto_install": True,
    "license": "LGPL-3",
    "category": "Customizations",
    "depends": ["gl_branding_lite", "portal"],
    "data": [
        "views/portal_templates.xml",
    ],
}
