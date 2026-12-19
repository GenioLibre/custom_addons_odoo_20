import logging

_logger = logging.getLogger(__name__)

# Campos de token que antes tenían tracking=True y dejaron su valor en el chatter.
TOKEN_FIELDS = ('tiktok_auth_code', 'tiktok_access_token')


def migrate(cr, version):
    # En Odoo 20 el seguimiento vive en el módulo mail_tracking: puede no existir.
    cr.execute("SELECT to_regclass('mail_tracking_value')")
    if not cr.fetchone()[0]:
        return

    cr.execute(
        """
        DELETE FROM mail_tracking_value tv
         USING ir_model_fields f
         WHERE tv.field_id = f.id
           AND f.model = 'res.partner'
           AND f.name IN %s
     RETURNING tv.mail_message_id
        """,
        [TOKEN_FIELDS],
    )
    message_ids = tuple({row[0] for row in cr.fetchall()})
    _logger.info("Eliminados %s valores de seguimiento con tokens de TikTok", len(message_ids))
    if not message_ids:
        return

    # Borra los mensajes que solo contenían ese seguimiento (sin texto ni adjuntos).
    cr.execute(
        """
        DELETE FROM mail_message m
         WHERE m.id IN %s
           AND m.message_type = 'notification'
           AND COALESCE(m.body::text, '') IN ('', '<p></p>')
           AND NOT EXISTS (SELECT 1 FROM mail_tracking_value tv WHERE tv.mail_message_id = m.id)
           AND NOT EXISTS (SELECT 1 FROM message_attachment_rel r WHERE r.message_id = m.id)
        """,
        [message_ids],
    )
    _logger.info("Eliminados %s mensajes vacíos del chatter", cr.rowcount)
