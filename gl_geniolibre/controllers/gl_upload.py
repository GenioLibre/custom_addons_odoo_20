# -*- coding: utf-8 -*-
from odoo import http
from odoo.http import request
from odoo.addons.web.controllers.binary import Binary

from ..models.ir_http import UPLOAD_FORM_MARGIN, gl_max_upload_size


def _upload_max_content_length(controller):
    # Odoo corta toda petición en 128 MB; los videos de las tareas pueden ser
    # más grandes, así que la subida de adjuntos usa el límite del módulo.
    return gl_max_upload_size(request.env) + UPLOAD_FORM_MARGIN


class GlBinary(Binary):

    @http.route('/web/binary/upload_attachment', type='http', auth="user",
                max_content_length=_upload_max_content_length)
    def upload_attachment(self, model, id, ufile):
        return super().upload_attachment(model, id, ufile)
