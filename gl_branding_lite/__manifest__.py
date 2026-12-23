# -*- coding: utf-8 -*-
{
    "name": "GenioLibre - Branding Lite",
    "version": "20.0.1.2.1",
    "author": "GenioLibre",
    "summary": "Quita la marca Odoo del backend, la pantalla de acceso y los correos",
    "description": """
        Branding básico para Odoo 20:
        - Título de ventana y favicon personalizados.
        - Sustituye "Odoo" por el nombre de marca en los textos de la interfaz
          (diálogos de error, notificaciones, título de pestaña, etc.).
        - Quita "Powered by Odoo" de la pantalla de acceso, pies de página
          del frontend y correos.
        - Oculta el bloque "Acerca de" de Ajustes y limpia el menú de usuario.
    """,
    "website": "https://geniolibre.com",
    "application": False,
    "installable": True,
    "license": "LGPL-3",
    "category": "Customizations",
    "depends": ["base_setup", "web", "mail", "auth_signup"],
    "data": [
        "views/gl_branding_lite.xml",
        "data/gl_debrand_data.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "gl_branding_lite/static/src/scss/searchview.scss",
            "gl_branding_lite/static/src/js/gl_debrand.js",
            "gl_branding_lite/static/src/js/gl_hide_user_menus.js",
            "gl_branding_lite/static/src/js/gl_web_window_title.js",
        ],
        "web.assets_frontend": [
            "gl_branding_lite/static/src/js/gl_debrand.js",
        ],
    },
}
