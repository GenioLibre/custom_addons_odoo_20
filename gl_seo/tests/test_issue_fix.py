# -*- coding: utf-8 -*-
import json

from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user

from ..services.fix_text import content_html, unverified


@tagged('post_install', '-at_install')
class TestIssueFix(TransactionCase):

    def setUp(self):
        super().setUp()
        site = self.env['gl.seo.website'].create({'name': 'Demo', 'url': 'https://demo.example'})
        page = self.env['gl.seo.page'].create({
            'website_id': site.id, 'url': 'https://demo.example/catalogo/',
            'raw_data': json.dumps({'text_sample': 'Camisetas a S/ 50 con 10% de descuento'})})
        audit = self.env['gl.seo.audit'].create({'website_id': site.id, 'state': 'done'})
        self.issue = self.env['gl.seo.issue'].create({
            'audit_id': audit.id, 'page_id': page.id, 'code': 'ai_contenido', 'severity': 'high',
            'message': 'Poco texto', 'recommendation': 'Agrega testimonios', 'source': 'ai'})

    def test_user_pastes_the_answer(self):
        user = new_test_user(self.env, login='seo_user', groups='base.group_user,gl_seo.group_gl_seo_user')
        issue = self.issue.with_user(user)
        self.assertEqual(issue.action_open()['res_id'], issue.id)
        issue.action_fix_prompt()
        self.assertIn('Nunca escribas testimonios', issue.fix_prompt)
        issue.fix_response = '```json\n%s\n```' % json.dumps({
            'tipo': 'mixto', 'contenido': '<h2>Camisetas</h2><p>65% poliéster, 10% de descuento, S/ 50</p>'
                                          '<h2>Testimonios</h2><script>x()</script>'[:-20],
            'codigo': '{"@type": "Product"}', 'datos_faltantes': ['Tallas']})
        issue.action_fix_apply()
        self.assertIn('<h2>Camisetas</h2>', issue.fix_content_html)
        self.assertEqual(issue.fix_code, '{"@type": "Product"}')
        self.assertIn('- Tallas', issue.fix_missing)
        self.assertIn('no salen en la web: 65%\n', issue.fix_missing)
        self.assertIn('testimonios', issue.fix_missing)

    def test_formats(self):
        flat = content_html('## Catálogo ### Clásico - **Material:** algodón ![x](/a.jpg "b") - **Precio:** 1 <b>')
        self.assertEqual(flat, '<h2>Catálogo</h2><h3>Clásico</h3><ul><li><strong>Material:</strong> algodón</li>'
                               '<li><strong>Precio:</strong> 1 &lt;b&gt;</li></ul>')
        self.assertTrue(content_html('<script type="x">a</script>').startswith('<pre>&lt;script'))
        self.assertNotIn('onclick', content_html('<p onclick="x()">a</p>'))
        self.assertFalse(content_html(''))
        self.assertFalse(unverified('Desde S/ 50', 'cuesta S/50'))
