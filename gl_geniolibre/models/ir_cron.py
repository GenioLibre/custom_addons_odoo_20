# -*- coding: utf-8 -*-
"""Las tareas programadas largas corren de noche: de día bloquean instalar o actualizar módulos."""
from datetime import datetime, time, timedelta, timezone

from odoo import api, fields, models

NIGHT_START = time(21, 0)  # hasta la medianoche, hora del administrador
SLOT_MINUTES = 5
# Corrían cada pocas horas sin necesitarlo: pasan a una vez por noche.
ONCE_A_NIGHT = ("gl_seo.ir_cron_gl_seo_audits",)


class IrCron(models.Model):
    _inherit = "ir.cron"

    @api.model
    def _gl_move_to_night(self):
        """Pasa a la franja de 21:00 a 24:00 las tareas diarias o más espaciadas que corren fuera de ella.

        Las de minutos u horas (publicar posts, enviar correos) siguen igual: de noche solamente,
        un post de las 10:00 saldría a las 21:00.
        """
        crons = self.sudo().search([], order="priority, id").try_lock_for_update(allow_referencing=True)
        for xmlid in ONCE_A_NIGHT:
            cron = self.env.ref(xmlid, raise_if_not_found=False)
            if cron and cron in crons and cron.interval_type in ("minutes", "hours"):
                cron.sudo().write({"interval_number": 1, "interval_type": "days"})
        tz = self.env["project.marketing"]._paid_refresh_timezone()
        now = datetime.now(tz)
        slot = 0
        for cron in crons:
            hours = {"minutes": 1 / 60, "hours": 1}.get(cron.interval_type, 24) * cron.interval_number
            local = cron.nextcall.replace(tzinfo=timezone.utc).astimezone(tz)
            if hours < 24 or local.time() >= NIGHT_START:
                continue
            start = datetime.combine(max(local.date(), now.date()), NIGHT_START, tz)
            target = start + timedelta(minutes=slot * SLOT_MINUTES % 180)
            if target <= now:
                target += timedelta(days=1)
            cron.nextcall = fields.Datetime.to_string(target.astimezone(timezone.utc))
            slot += 1
