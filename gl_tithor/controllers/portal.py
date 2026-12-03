import base64

from odoo import fields, http
from odoo.http import request
from odoo.tools import consteq

STEPS = [
    ('design', 'Diseño', 'Preparamos y aprobamos el diseño de tus prendas.'),
    ('printing', 'Impresión', 'Imprimimos los diseños sobre la tela.'),
    ('cutting', 'Corte', 'Cortamos las piezas de cada prenda.'),
    ('sewing', 'Confección', 'Cosemos y terminamos tus prendas.'),
    ('delivery', 'Despacho', 'Tu pedido está listo y en camino.'),
    ('done', 'Entregado', 'Pedido entregado. ¡Gracias por confiar en Tithor!'),
]


class GlConfectionPortal(http.Controller):

    def _get_order(self, order_id, token):
        order = request.env['gl.confection.order'].sudo().browse(order_id).exists()
        if not order or not order.portal_token or not token or not consteq(order.portal_token, token):
            return None
        return order

    @http.route('/confeccion/<int:order_id>/<string:token>', type='http', auth='public', website=False, sitemap=False)
    def confection_portal(self, order_id, token, **kw):
        order = self._get_order(order_id, token)
        if not order:
            return request.not_found()
        # Reposiciones se muestra al cliente como "Despacho" (sigue en curso).
        state = 'delivery' if order.state == 'replacement' else order.state
        keys = [s[0] for s in STEPS]
        current = keys.index(state) if state in keys else 0
        steps = []
        for idx, (key, label, desc) in enumerate(STEPS):
            status = 'done' if idx < current or order.state == 'done' else ('current' if idx == current else 'pending')
            steps.append({'label': label, 'desc': desc, 'status': status, 'num': idx + 1})
        progress = 100 if order.state == 'done' else round(current * 100 / (len(STEPS) - 1))
        lines = order.sale_order_id.order_line.filtered(lambda l: not l.display_type and l.product_id)
        html = request.env['ir.ui.view'].sudo()._render_template('gl_tithor.confection_portal_page', {
            'order': order,
            'steps': steps,
            'current_step': steps[current],
            'progress': progress,
            'lines': lines,
            'token': token,
            'today': fields.Date.context_today(order),
            'delivery_label': dict(order._fields['delivery_type'].selection).get(order.delivery_type),
        })
        return request.make_response(
            '<!DOCTYPE html>\n' + str(html),
            [('Content-Type', 'text/html; charset=utf-8'), ('X-Robots-Tag', 'noindex, nofollow')],
        )

    @http.route('/confeccion/<int:order_id>/<string:token>/mockup', type='http', auth='public', website=False, sitemap=False)
    def confection_portal_mockup(self, order_id, token, **kw):
        order = self._get_order(order_id, token)
        if not order or not order.mockup_image:
            return request.not_found()
        data = base64.b64decode(order.mockup_image)
        mimetype = 'image/png' if data[:4] == b'\x89PNG' else 'image/jpeg'
        return request.make_response(data, [('Content-Type', mimetype), ('Cache-Control', 'private, max-age=300')])
