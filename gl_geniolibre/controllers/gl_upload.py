# -*- coding: utf-8 -*-
import os
import re
import time

from odoo import _, http
from odoo.exceptions import AccessError
from odoo.http import request
from odoo.addons.web.controllers.binary import Binary

from ..models.ir_http import UPLOAD_FORM_MARGIN, gl_max_upload_size

PART_DIR = 'gl_upload'
PART_MAX_AGE = 24 * 3600


def _upload_max_content_length(controller):
    # Odoo corta toda petición en 128 MB; los videos de las tareas pueden ser
    # más grandes, así que la subida de adjuntos usa el límite del módulo.
    return gl_max_upload_size(request.env) + UPLOAD_FORM_MARGIN


def _remove_file(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _remove_stale_parts(directory):
    """Borra los trozos de subidas que nunca terminaron."""
    limit = time.time() - PART_MAX_AGE
    for entry in os.scandir(directory):
        try:
            if entry.stat().st_mtime < limit:
                _remove_file(entry.path)
        except FileNotFoundError:
            pass


class GlBinary(Binary):

    @http.route('/web/binary/upload_attachment', type='http', auth="user",
                max_content_length=_upload_max_content_length)
    def upload_attachment(self, model, id, ufile):
        return super().upload_attachment(model, id, ufile)

    @http.route('/gl_geniolibre/upload_chunk', type='http', auth='user', methods=['POST'])
    def upload_chunk(self, upload_id, offset, total, filename, model, id, ufile, mimetype=''):
        """Recibe un archivo por trozos. Así ninguna petición es grande ni larga
        y un corte de red solo obliga a repetir un trozo. Con el último trozo
        crea el adjunto y responde igual que ``upload_attachment``."""
        def error(message, status):
            return request.make_json_response({'error': message}, status=status)

        if not request.env.user._is_internal():
            return error(_("No tienes permiso para subir archivos aquí."), 403)
        offset, total = int(offset), int(total)
        if not re.fullmatch(r'[0-9a-f]{16}', upload_id) or offset < 0 or total <= 0:
            return error(_("Subida no válida."), 400)
        if total > gl_max_upload_size(request.env):
            return error(_("El archivo es demasiado grande para el servidor."), 413)

        Attachment = request.env['ir.attachment']
        directory = Attachment._full_path(PART_DIR)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, f'{request.env.uid}-{upload_id}.part')
        if offset == 0:
            _remove_stale_parts(directory)

        if offset and (not os.path.exists(path) or os.path.getsize(path) < offset):
            return error(_("La subida se interrumpió. Vuelve a subir el archivo."), 409)
        with open(path, 'r+b' if offset else 'w+b') as part:
            # Un trozo repetido (se perdió la respuesta) se escribe encima.
            part.truncate(offset)
            part.seek(offset)
            while data := ufile.stream.read(1024 * 1024):
                part.write(data)
            part.flush()
            received = part.tell()
            if received > total:
                _remove_file(path)
                return error(_("Subida no válida."), 400)
            if received < total:
                return request.make_json_response({'received': received})

            try:
                attachment = Attachment._upload_file(part, {
                    'name': filename,
                    'mimetype': mimetype or 'application/octet-stream',
                    'res_model': model,
                    'res_id': int(id),
                })
                attachment._post_add_create()
            except AccessError:
                _remove_file(path)
                return error(_("No tienes permiso para subir archivos aquí."), 403)

        # Si la transacción se reintenta, el archivo todavía hace falta.
        request.env.cr.postcommit.add(lambda: _remove_file(path))
        return request.make_json_response([{
            'filename': attachment.name,
            'mimetype': attachment.mimetype,
            'id': attachment.id,
            'size': attachment.file_size,
        }])
