import hmac

from odoo import fields, http
from odoo.http import request
from odoo.tools.mimetypes import guess_mimetype

PREVIEW_MIMETYPES = {'image/jpeg', 'image/png', 'image/gif', 'image/webp'}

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
        if not order or not order.portal_token or not token or not hmac.compare_digest(order.portal_token, token):
            return None
        return order

    @http.route('/confeccion/<int:order_id>/<string:token>', type='http', auth='public', sitemap=False)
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
        html = request.env['ir.qweb'].sudo()._render('gl_tithor.confection_portal_page', {
            'conf': order,
            'steps': steps,
            'current_step': steps[current],
            'progress': progress,
            'lines': lines,
            'token': token,
            'attachments': (order.design_file_ids | order.printing_file_ids).filtered(lambda item: item.type == 'binary').sorted('id'),
            'preview_mimetypes': PREVIEW_MIMETYPES,
            'show_delivery': state == 'delivery',
            'today': fields.Date.context_today(order),
            'delivery_label': dict(order._fields['delivery_type'].selection).get(order.delivery_type),
        })
        return request.make_response(
            '<!DOCTYPE html>\n' + str(html),
            [('Content-Type', 'text/html; charset=utf-8'), ('X-Robots-Tag', 'noindex, nofollow')],
        )

    @http.route('/confeccion/<int:order_id>/<string:token>/mockup', type='http', auth='public', sitemap=False)
    def confection_portal_mockup(self, order_id, token, **kw):
        order = self._get_order(order_id, token)
        if not order or not order.mockup_image:
            return request.not_found()
        data = order.mockup_image.content
        mimetype = 'image/png' if data[:4] == b'\x89PNG' else 'image/jpeg'
        return request.make_response(data, [('Content-Type', mimetype), ('Cache-Control', 'private, max-age=300')])

    @http.route('/confeccion/<int:order_id>/<string:token>/archivos/<int:attachment_id>',
                type='http', auth='public', sitemap=False)
    def confection_portal_attachment(self, order_id, token, attachment_id, **kw):
        order = self._get_order(order_id, token)
        if not order:
            return request.not_found()
        attachments = order.design_file_ids | order.printing_file_ids
        attachment = attachments.filtered(lambda item: item.id == attachment_id and item.type == 'binary')
        if not attachment:
            return request.not_found()
        stream = attachment._to_http_stream()
        stream.public = False
        return stream.get_response(as_attachment=attachment.mimetype not in PREVIEW_MIMETYPES)

    @http.route('/confeccion/<int:order_id>/<string:token>/imagen/<string:kind>',
                type='http', auth='public', sitemap=False)
    def confection_portal_image(self, order_id, token, kind, **kw):
        order = self._get_order(order_id, token)
        if not order:
            return request.not_found()
        if kind == 'confeccion':
            image = order.sewing_photo
        elif kind == 'comprobante' and order.state in ('delivery', 'replacement'):
            image = order.delivery_voucher
        else:
            return request.not_found()
        if not image:
            return request.not_found()
        data = image.content
        mimetype = guess_mimetype(data)
        if mimetype not in PREVIEW_MIMETYPES:
            return request.not_found()
        return request.make_response(data, [
            ('Content-Type', mimetype),
            ('Cache-Control', 'private, no-store'),
        ])
