{
    'name': 'GenioLibre - AI ChatBot',
    'version': '20.0.1.0.0',
    'author': 'GenioLibre',
    'summary': 'Gestiona conversaciones y respuestas rápidas de WhatsApp desde Odoo.',
    'website': 'https://geniolibre.com',
    'application': True,
    'license': 'LGPL-3',
    'category': 'Customizations',
    'depends': ['base_setup', 'sale', 'web'],
    'external_dependencies': {'python': ['requests']},
    'data': [
        'security/ir.access.csv',
        'views/gl_res_config_settings_views.xml',
        'views/gl_whatsapp_chatroom_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'gl_chatbot/static/src/components/ChatroomView.js',
            'gl_chatbot/static/src/components/ChatroomView.xml',
            'gl_chatbot/static/src/components/ChatroomView.css',
        ],
    },
}
