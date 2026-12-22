# -*- coding: utf-8 -*-
from odoo import models

from .project_task import MAX_VIDEO_UPLOAD_BYTES

# Margen para el resto del formulario multipart (cabeceras, csrf, ids).
UPLOAD_FORM_MARGIN = 16 * 1024 * 1024


def gl_max_upload_size(env):
    """Tamaño máximo de archivo: el parámetro web.max_file_upload_size,
    pero nunca menos que el límite de videos del módulo."""
    configured = env['ir.config_parameter'].sudo().get_int('web.max_file_upload_size', 0)
    return max(configured, MAX_VIDEO_UPLOAD_BYTES)


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    def session_info(self):
        result = super().session_info()
        result['max_file_upload_size'] = gl_max_upload_size(self.env)
        return result
