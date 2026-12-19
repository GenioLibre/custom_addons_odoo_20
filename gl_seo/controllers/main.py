# -*- coding: utf-8 -*-
import io
import os
import zipfile

from odoo import http
from odoo.http import content_disposition, request

PLUGIN_SLUG = 'gl-seo-connector'
PLUGIN_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'wordpress', PLUGIN_SLUG)


def build_plugin_zip():
    """Zip instalable en WordPress (Plugins > Añadir nuevo > Subir plugin).

    WordPress espera la carpeta del plugin en la raíz del zip.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for root, _dirs, files in os.walk(PLUGIN_DIR):
            for name in sorted(files):
                path = os.path.join(root, name)
                zf.write(path, os.path.join(PLUGIN_SLUG, os.path.relpath(path, PLUGIN_DIR)))
    return buf.getvalue()


class GlSeoController(http.Controller):

    @http.route('/gl_seo/plugin/download', type='http', auth='user', methods=['GET'])
    def download_plugin(self):
        if not request.env.user.has_group('gl_seo.group_gl_seo_manager'):
            raise request.not_found()
        data = build_plugin_zip()
        return request.make_response(data, headers=[
            ('Content-Type', 'application/zip'),
            ('Content-Length', str(len(data))),
            ('Content-Disposition', content_disposition('%s.zip' % PLUGIN_SLUG)),
        ])
