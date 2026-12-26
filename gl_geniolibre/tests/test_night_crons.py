# -*- coding: utf-8 -*-
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install")
class TestNightCrons(TransactionCase):

    def test_long_jobs_run_at_night(self):
        Cron = self.env["ir.cron"]
        self.env.ref("base.user_admin").tz = "America/Lima"
        lima = ZoneInfo("America/Lima")
        noon = datetime.now(lima).replace(hour=12, minute=0, second=0, microsecond=0) + timedelta(days=3)
        daily = self.env.ref("gl_geniolibre.ir_cron_tiktok_renew_token")
        social = self.env.ref("gl_geniolibre.ir_cron_sync_social_metrics")
        publish = self.env.ref("gl_geniolibre.ir_cron_publicar_post")
        noon_utc = noon.astimezone(timezone.utc).replace(tzinfo=None)
        long_jobs = [("interval_type", "in", ("days", "weeks", "months"))]
        (Cron.search(long_jobs) + publish).write({"nextcall": noon_utc})
        self.env["gl.social.daily"]._schedule_social_metrics_cron()
        social_call = social.nextcall

        Cron._gl_move_to_night()
        self.assertEqual(publish.nextcall, noon_utc, "Los posts salen a su hora")
        self.assertEqual(social.nextcall, social_call, "La que ya es de noche no se mueve")
        self.assertEqual(daily.nextcall.replace(tzinfo=timezone.utc).astimezone(lima).date(), noon.date())
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        for cron in Cron.search(long_jobs):
            local = cron.nextcall.replace(tzinfo=timezone.utc).astimezone(lima)
            self.assertGreaterEqual(local.time(), time(21, 0), cron.name)
            self.assertGreater(cron.nextcall, now, cron.name)
        before = Cron.search([]).mapped("nextcall")
        Cron._gl_move_to_night()
        self.assertEqual(Cron.search([]).mapped("nextcall"), before, "Repetirlo no cambia nada")
