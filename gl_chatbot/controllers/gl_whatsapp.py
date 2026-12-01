import hashlib
import hmac
import json

from odoo import http
from odoo.http import request


class WhatsAppBotController(http.Controller):

    @http.route('/whatsapp/webhook', type='http', auth='public', methods=['GET'], save_session=False)
    def verify_webhook(self, **kwargs):
        verify_token = request.env['ir.config_parameter'].sudo().get_str('whatsapp.verify_token')
        token = kwargs.get('hub.verify_token', '')
        challenge = kwargs.get('hub.challenge', '')

        if (
            kwargs.get('hub.mode') == 'subscribe'
            and verify_token
            and challenge
            and hmac.compare_digest(token.encode(), verify_token.encode())
        ):
            return request.make_response(challenge, [('Content-Type', 'text/plain')])
        return request.make_response('Token inválido', status=403)

    @http.route('/whatsapp/webhook', type='http', auth='public', csrf=False, methods=['POST'], save_session=False)
    def whatsapp_webhook_post(self, **kwargs):
        config = request.env['ir.config_parameter'].sudo()
        secret = config.get_str('whatsapp.app_secret')
        signature = request.httprequest.headers.get('X-Hub-Signature-256', '')
        body = request.httprequest.get_data()
        if not secret:
            return request.make_response('Firma inválida', status=403)
        expected = b'sha256=' + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest().encode()
        if not hmac.compare_digest(signature.encode(), expected):
            return request.make_response('Firma inválida', status=403)

        try:
            payload = json.loads(body)
            events = []
            if payload.get('object') == 'whatsapp_business_account':
                for entry in payload.get('entry', []):
                    for change in entry.get('changes', []):
                        if change.get('field') != 'messages':
                            continue
                        value = change.get('value') or {}
                        phone_id = (value.get('metadata') or {}).get('phone_number_id')
                        messages = value.get('messages', [])
                        if not isinstance(messages, list) or any(not isinstance(msg, dict) for msg in messages):
                            raise ValueError("Invalid WhatsApp messages")
                        if isinstance(phone_id, str) and phone_id.isascii() and phone_id.isdigit():
                            events.extend((phone_id, message) for message in messages)
        except (ValueError, TypeError, AttributeError):
            return request.make_response('JSON inválido', status=400)

        chatrooms = request.env['whatsapp.chatroom'].sudo()
        configured_phone_id = config.get_str('whatsapp.phone_number_id')
        for phone_id, message in events:
            if not configured_phone_id or phone_id == configured_phone_id:
                chatrooms._receive_whatsapp_message(phone_id, message)

        return request.make_response('OK', [('Content-Type', 'text/plain')])
