import base64
import binascii
import logging
import re
from datetime import UTC, datetime

import requests
from psycopg2.errors import UniqueViolation

from odoo import api, fields, models
from odoo.exceptions import ConcurrencyError, UserError


_logger = logging.getLogger(__name__)

# Keep base64-encoded documents within Odoo's 128 MiB HTTP request limit.
_ATTACHMENT_TYPES = {
    'image/jpeg': ('image', 5),
    'image/png': ('image', 5),
    'application/pdf': ('document', 90),
    'application/vnd.ms-excel': ('document', 90),
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': ('document', 90),
}

_INCOMING_TYPES = {'image': 'image', 'document': 'file', 'audio': 'audio', 'video': 'video', 'sticker': 'image'}


class WhatsappChatroom(models.Model):
    _name = 'whatsapp.chatroom'
    _description = 'WhatsApp Chatroom'
    _rec_name = 'name'

    name = fields.Char(string='Chat Name', required=True)
    phone_number = fields.Char(string='Phone Number', required=True, help="Número de teléfono del cliente.")
    whatsapp_phone_number_id = fields.Char(copy=False, readonly=True)
    _whatsapp_room_unique = models.Constraint('UNIQUE(whatsapp_phone_number_id, phone_number)')

    partner_id = fields.Many2one('res.partner', string='Cliente')
    last_message = fields.Text(string='Último Mensaje')
    last_message_time = fields.Datetime(string='Hora del Último Mensaje')
    message_ids = fields.One2many('whatsapp.chatmessage', 'chatroom_id', string='Mensajes')
    active = fields.Boolean(default=True)
    state = fields.Selection([
        ('open', 'Abierto'),
        ('closed', 'Cerrado'),
    ], string='Estado', default='open')
    has_partner = fields.Boolean(compute="_compute_has_partner", string="Tiene Cliente")

    @api.depends('partner_id')
    def _compute_has_partner(self):
        for record in self:
            record.has_partner = bool(record.partner_id)

    def set_closed(self):
        for record in self:
            record.state = 'closed'

    def set_open(self):
        for record in self:
            record.state = 'open'

    @api.model
    def handle_incoming_message(
        self, phone_number, message_text, message_type='text', sender='client', timestamp=None,
        external_message_id=None, media_url=None, media_filename=None, media_mimetype=None,
    ):
        return self._store_incoming_message(phone_number, {
            'message': message_text,
            'message_type': message_type,
            'sender': sender,
            'timestamp': timestamp,
            'external_message_id': external_message_id,
            'media_url': media_url,
            'media_filename': media_filename,
            'media_mimetype': media_mimetype,
        }).id

    @api.model
    def _receive_whatsapp_message(self, phone_id, message):
        phone_number = message.get('from')
        external_id = message.get('id')
        if not isinstance(phone_number, str) or not phone_number or not isinstance(external_id, str) or not external_id:
            return

        try:
            timestamp = datetime.fromtimestamp(int(message['timestamp']), UTC).replace(tzinfo=None)
        except (KeyError, ValueError, TypeError, OverflowError, OSError):
            timestamp = fields.Datetime.now()

        kind = message.get('type')
        if not isinstance(kind, str):
            return
        media = message.get(kind) or {}
        if not isinstance(media, dict):
            return
        if kind == 'text':
            content = media.get('body')
        elif kind == 'interactive':
            reply = media.get(media.get('type')) or {}
            content = reply.get('title') if isinstance(reply, dict) else None
        elif kind == 'button':
            content = media.get('text')
        else:
            content = media.get('caption') or media.get('filename')
        content = content or self.env._("Mensaje de WhatsApp (%s)", kind or 'unknown')

        self._store_incoming_message(phone_number, {
            'message': content,
            'message_type': _INCOMING_TYPES.get(kind, 'text'),
            'sender': 'client',
            'timestamp': timestamp,
            'external_message_id': external_id,
            'media_filename': media.get('filename'),
            'media_mimetype': media.get('mime_type'),
            'whatsapp_media_id': media.get('id') if kind in _INCOMING_TYPES else None,
            'whatsapp_phone_number_id': phone_id,
        })

    @api.model
    def _store_incoming_message(self, phone_number, values):
        messages = self.env['whatsapp.chatmessage']
        external_id = values.get('external_message_id')
        phone_id = values.get('whatsapp_phone_number_id')
        if external_id:
            duplicate_domain = [('external_message_id', '=', external_id)]
            if phone_id:
                duplicate_domain.append(('whatsapp_phone_number_id', 'in', [False, phone_id]))
            existing = messages.search(duplicate_domain, limit=1)
            if existing:
                return existing.chatroom_id
        values['timestamp'] = fields.Datetime.to_datetime(values.get('timestamp')) or fields.Datetime.now()

        rooms = self.with_context(active_test=False)
        domain = [('phone_number', '=', phone_number)]
        if phone_id:
            chatroom = rooms.search([*domain, ('whatsapp_phone_number_id', '=', phone_id)], limit=1)
            if not chatroom:
                chatroom = rooms.search([*domain, ('whatsapp_phone_number_id', '=', False)], limit=1)
        else:
            chatroom = rooms.search(domain, limit=1)

        try:
            with self.env.cr.savepoint():
                if chatroom:
                    update = {'state': 'open', 'active': True}
                    if phone_id and not chatroom.whatsapp_phone_number_id:
                        update['whatsapp_phone_number_id'] = phone_id
                    if not chatroom.last_message_time or values['timestamp'] >= chatroom.last_message_time:
                        update.update(last_message=values['message'], last_message_time=values['timestamp'])
                    chatroom.write(update)
                else:
                    chatroom = rooms.create({
                        'name': self.env._("Chat con %s", phone_number),
                        'phone_number': phone_number,
                        'whatsapp_phone_number_id': phone_id,
                        'last_message': values['message'],
                        'last_message_time': values['timestamp'],
                    })
                messages.create(dict(values, chatroom_id=chatroom.id))
        except UniqueViolation as error:
            if error.diag.constraint_name in {
                self._whatsapp_room_unique.full_name(self),
                messages._whatsapp_message_unique.full_name(messages),
            }:
                raise ConcurrencyError("Concurrent WhatsApp webhook") from error
            raise
        return chatroom

    def send_whatsapp_message(self, text='', attachment=None):
        self.ensure_one()
        self.check_access('write')
        messages = self.env['whatsapp.chatmessage']
        messages.check_access('create')
        if not self.active or self.state != 'open':
            raise UserError(self.env._("Abre la conversación antes de enviar un mensaje."))
        if not isinstance(text, str) or len(text.strip()) > (1024 if attachment else 4096):
            raise UserError(self.env._("El texto supera la longitud permitida por WhatsApp."))
        text = text.strip()
        if not text and not attachment:
            raise UserError(self.env._("Escribe un mensaje o adjunta un archivo."))

        config = self.env['ir.config_parameter'].sudo()
        token = config.get_str('whatsapp.token_api')
        phone_id = config.get_str('whatsapp.phone_number_id', '')
        version = config.get_str('whatsapp.graph_version', '')
        if not token or not re.fullmatch(r'[0-9]+', phone_id) or not re.fullmatch(r'v[0-9]+\.[0-9]+', version):
            raise UserError(self.env._("Configura el token, el ID del número de WhatsApp y la versión de Graph API."))
        if self.whatsapp_phone_number_id and self.whatsapp_phone_number_id != phone_id:
            raise UserError(self.env._("La conversación pertenece a otro número de WhatsApp."))
        phone = re.sub(r'[+ ()-]', '', self.phone_number)
        if not re.fullmatch(r'[0-9]{5,15}', phone):
            raise UserError(self.env._("El contacto necesita un número de WhatsApp válido con código de país."))

        message_type = 'text'
        filename = mimetype = content = None
        if attachment:
            filename, mimetype, content = self._decode_whatsapp_attachment(attachment)
            message_type = _ATTACHMENT_TYPES[mimetype][0]

        # Flush the local changes before calling Meta so a conflicting room update is retried before sending.
        now = fields.Datetime.now()
        preview = text or filename
        self.write({'last_message': preview, 'last_message_time': now})
        message = messages.create({
            'chatroom_id': self.id,
            'sender': 'user',
            'message': preview,
            'timestamp': now,
            'message_type': 'file' if message_type == 'document' else message_type,
            'media_filename': filename,
            'media_mimetype': mimetype,
            'whatsapp_phone_number_id': phone_id,
        })
        self.env.flush_all()

        url = f'https://graph.facebook.com/{version}/{phone_id}'
        headers = {'Authorization': f'Bearer {token}'}
        payload = {'messaging_product': 'whatsapp', 'to': phone, 'type': message_type}
        if attachment:
            media = self._post_to_meta(
                f'{url}/media', headers,
                data={'messaging_product': 'whatsapp'},
                files={'file': (filename, content, mimetype)},
            )
            media_id = media.get('id')
            if not media_id:
                raise UserError(self.env._("WhatsApp no devolvió el identificador del archivo."))
            payload[message_type] = {'id': media_id}
            if text:
                payload[message_type]['caption'] = text
            if message_type == 'document':
                payload[message_type]['filename'] = filename
            message.whatsapp_media_id = media_id
        else:
            payload['text'] = {'body': text}

        response = self._post_to_meta(f'{url}/messages', headers, json=payload)
        accepted = response.get('messages') or []
        if not accepted or not accepted[0].get('id'):
            raise UserError(self.env._("WhatsApp no devolvió la confirmación de envío."))
        message.external_message_id = accepted[0]['id']
        return message.id

    def _decode_whatsapp_attachment(self, attachment):
        if not isinstance(attachment, dict):
            raise UserError(self.env._("El archivo adjunto no es válido."))
        mimetype = attachment.get('mimetype')
        filename = attachment.get('name')
        encoded = attachment.get('data')
        if not isinstance(mimetype, str) or mimetype not in _ATTACHMENT_TYPES:
            raise UserError(self.env._("Adjunta un archivo JPG, PNG, PDF o Excel."))
        if not isinstance(filename, str) or not filename or not isinstance(encoded, str):
            raise UserError(self.env._("El archivo adjunto no es válido."))
        limit = _ATTACHMENT_TYPES[mimetype][1] * 1024 * 1024
        if len(encoded) > 4 * ((limit + 2) // 3):
            raise UserError(self.env._("El archivo supera el tamaño permitido por WhatsApp."))
        try:
            content = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as error:
            raise UserError(self.env._("El archivo adjunto no es válido.")) from error
        if not content or len(content) > limit:
            raise UserError(self.env._("El archivo está vacío o supera el tamaño permitido por WhatsApp."))
        return filename, mimetype, content

    def _post_to_meta(self, url, headers, **kwargs):
        try:
            response = requests.post(url, headers=headers, timeout=(5, 25), allow_redirects=False, **kwargs)
            response.raise_for_status()
            result = response.json()
        except requests.exceptions.RequestException as error:
            status = error.response.status_code if error.response is not None else None
            _logger.warning("WhatsApp API request failed (%s, HTTP %s)", type(error).__name__, status)
            raise UserError(self.env._("WhatsApp no confirmó la solicitud. Verifica la conexión y el estado del envío.")) from error
        if not isinstance(result, dict):
            raise UserError(self.env._("WhatsApp devolvió una respuesta inesperada."))
        return result


class WhatsappChatMessage(models.Model):
    _name = 'whatsapp.chatmessage'
    _description = 'Mensaje de WhatsApp'
    _order = 'timestamp asc, id asc'

    chatroom_id = fields.Many2one('whatsapp.chatroom', string='Chatroom', ondelete='cascade')
    sender = fields.Selection([
        ('user', 'Usuario'),
        ('bot', 'Bot'),
        ('client', 'Cliente')
    ], string='Remitente')
    message = fields.Text(string='Mensaje')
    timestamp = fields.Datetime(string='Fecha y Hora')
    message_type = fields.Selection([
        ('text', 'Texto'),
        ('image', 'Imagen'),
        ('file', 'Archivo'),
        ('audio', 'Audio'),
        ('video', 'Video'),
    ], string='Tipo de Mensaje', default='text')

    external_message_id = fields.Char(string="ID del Mensaje en WhatsApp", index=True)
    whatsapp_phone_number_id = fields.Char(copy=False, readonly=True)
    whatsapp_media_id = fields.Char(copy=False, readonly=True)
    _whatsapp_message_unique = models.Constraint('UNIQUE(whatsapp_phone_number_id, external_message_id)')

    media_url = fields.Char(string="URL del Archivo/Multimedia")
    media_filename = fields.Char(string="Nombre del Archivo")
    media_mimetype = fields.Char(string="Tipo MIME")


class MensajesAutomaticos(models.Model):
    _name = 'mensajes.automaticos'
    _description = 'Mensajes Automáticos para Chatbot'

    name = fields.Char(string='Nombre del Mensaje', required=True)
    contenido = fields.Text(string='Contenido del Mensaje', required=True)
    activo = fields.Boolean(string='Activo', default=True)
    prioridad = fields.Integer(string='Prioridad', default=10)
