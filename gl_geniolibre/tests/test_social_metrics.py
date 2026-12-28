# -*- coding: utf-8 -*-
"""Histórico diario: pedir solo lo que falta y no convertir fallos en ceros."""
import json
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qsl, unquote, urlsplit

import requests
from freezegun import freeze_time

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user
from odoo.tools import mute_logger

from ..models.gl_social_metrics import META_TZ
from ..models.project_project import merge_final_linkedin_data
from .test_project_marketing_flow import FakeResponse

LOGGER = "odoo.addons.gl_geniolibre.models.gl_social_metrics"


def meta_error(message, code):
    return FakeResponse({"error": {"message": message, "code": code}}, 400)


@tagged("post_install", "-at_install")
class TestSocialMetrics(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        icp = cls.env["ir.config_parameter"].sudo()
        icp.set_str("gl_facebook.api_version", "v26.0")
        icp.set_str("linkedin.access_token", "")
        cls.Daily = cls.env["gl.social.daily"]
        cls.Post = cls.env["gl.social.post"]
        cls.last = cls.Daily._last_closed_day()
        cls.partner = cls.env["res.partner"].create({
            "name": "Cliente métricas", "facebook_page_id": "123", "facebook_page_access_token": "PAGE-TOKEN",
        })

    def setUp(self):
        super().setUp()
        self.calls = []
        self.rejected = set()        # métricas que Meta no acepta
        self.broken_days = set()     # días de Instagram que fallan
        self.auth_error = False
        self.posts = []
        self.startPatcher(patch("requests.request", self._request))

    # ---- API falsa -----------------------------------------------------
    def _request(self, method, url, params=None, headers=None, **kw):
        parts = urlsplit(url)
        params = {**dict(parse_qsl(parts.query)), **(params or {})}
        self.calls.append((parts.path, params))
        self.assertTrue(kw.get("timeout"), "Toda llamada necesita timeout")
        if "linkedin" in parts.netloc:
            return self._linkedin(parts, params)
        if "tiktok" in parts.netloc:
            return self._tiktok(parts, params)
        if self.auth_error:
            return meta_error("Error validating access token", 190)
        path = parts.path.split("/", 2)[-1]
        if path in ("123/feed", "ig1/media"):
            return FakeResponse({"data": self.posts})
        if path == "ig1":
            return FakeResponse({"followers_count": 900})
        metrics = params.get("metric", "").split(",")
        if set(metrics) & self.rejected:
            return meta_error("(#100) invalid metric", 100)
        if params.get("breakdown") == "is_from_ads":
            return FakeResponse({"data": [{"name": metrics[0], "values": [
                {**value, "value": 4, "is_from_ads": "1"} for value in self._facebook_values(params)]}]})
        if params.get("breakdown") == "media_product_type":
            return FakeResponse({"data": [{"name": "views", "total_value": {"value": 5, "breakdowns": [
                {"results": [{"dimension_values": ["AD"], "value": 2}]}]}}]})
        if path == "123/insights":
            return FakeResponse({"data": [
                {"name": m, "values": self._facebook_values(params)} for m in metrics]})
        if path == "ig1/insights":
            day = datetime.fromtimestamp(params["since"], META_TZ).date()
            if day in self.broken_days:
                raise requests.exceptions.ConnectionError(f"{url}?access_token=PAGE-TOKEN")
            return FakeResponse({"data": [{"name": m, "total_value": {"value": 5}} for m in metrics]})
        return FakeResponse({"data": [{"name": m, "values": [{"value": 7}]} for m in metrics]})

    def _facebook_values(self, params):
        values = []
        day = datetime.fromtimestamp(params["since"], META_TZ)
        while True:
            day = (day + timedelta(hours=26)).replace(hour=0)
            if day.timestamp() > params["until"]:
                return values
            values.append({"value": 10, "end_time": day.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")})

    def _linkedin(self, parts, params):
        query = unquote(parts.query)
        ms = lambda day: int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)
        days = [{"timeRange": {"start": ms(self.last - timedelta(days=i))}} for i in range(3)]
        stats = {"impressionCount": 20, "uniqueImpressionsCount": 8, "likeCount": 2, "clickCount": 1}
        if "organizationPageStatistics" in parts.path:
            return FakeResponse({"message": "Not enough permissions"}, 403)
        if "FollowerStatistics" in parts.path:
            if "timeIntervals" in query:
                return FakeResponse({"elements": [{**d, "followerGains": {"organicFollowerGain": 3}} for d in days]})
            return FakeResponse({"elements": [{"followerCountsByGeoCountry": [
                {"followerCounts": {"organicFollowerCount": 40}}, {"followerCounts": {"organicFollowerCount": 2}}]}]})
        if parts.path.endswith("/posts"):
            return FakeResponse({"elements": [
                {"id": f"urn:li:{kind}:1", "publishedAt": ms(self.last), "lifecycleState": "PUBLISHED",
                 "commentary": "Hola"} for kind in ("share", "ugcPost")]})
        for kind, param in (("share", "&shares="), ("ugcPost", "&ugcPosts=")):
            if param in query:
                return FakeResponse({"elements": [{kind: f"urn:li:{kind}:1", "totalShareStatistics": stats}]})
        return FakeResponse({"elements": [{**d, "totalShareStatistics": stats} for d in days]})

    def _tiktok(self, parts, params):
        if "user/info" in parts.path:
            return FakeResponse({"data": {"user": {"follower_count": 77}}})
        created = int(datetime(self.last.year, self.last.month, self.last.day, 12, tzinfo=timezone.utc).timestamp())
        return FakeResponse({"data": {"has_more": False, "videos": [
            {"id": "v1", "create_time": created, "title": "Video", "view_count": 50, "like_count": 4},
            {"id": "v0", "create_time": created - 90 * 86400, "title": "Viejo", "view_count": 9},
        ]}})

    # ---- Ayudas --------------------------------------------------------
    def _rows(self, network="facebook"):
        return self.Daily.search([("partner_id", "=", self.partner.id), ("network", "=", network)])

    def _day(self, ago):
        return self.last - timedelta(days=ago)

    def _sync(self, ago_from, ago_to=0, **kw):
        self.calls.clear()
        return self.Daily._sync_range(self.partner, self._day(ago_from), self._day(ago_to), **kw)

    def _insight_calls(self):
        return [
            params for path, params in self.calls if path.endswith("/insights") and "breakdown" not in params]

    def _use_instagram(self):
        self.partner.sudo().write({"facebook_page_id": False, "instagram_page_id": "ig1"})

    # ---- Pruebas -------------------------------------------------------
    def test_facebook_days_are_mapped_and_not_repeated(self):
        self.assertFalse(self._sync(9))
        rows = self._rows()
        self.assertEqual(sorted(rows.mapped("date")), [self._day(i) for i in range(9, -1, -1)])
        self.assertEqual(set(rows.mapped("views")), {10})
        self.assertEqual((set(rows.mapped("views_paid")), set(rows.mapped("views_organic"))), ({4}, {6}))
        self.assertEqual(rows[0].unavailable, "followers_gained,likes,comments,shares,saves,clicks")
        self.assertEqual(len(self._insight_calls()), 1)
        # Rango cerrado y ya guardado: no se consulta ningún día.
        self._sync(9, 5)
        self.assertFalse(self._insight_calls())

    def test_only_missing_and_recent_days_are_requested(self):
        self._sync(9)
        self._rows().filtered(lambda r: r.date == self._day(7)).unlink()
        pending = self.Daily._pending_days(self.partner, "facebook", self._day(9), self.last)
        self.assertEqual(pending, [self._day(7)] + [self._day(i) for i in range(2, -1, -1)])

    def test_chunks_newest_first(self):
        days = [self._day(i) for i in (0, 1, 2, 3, 6)]
        self.assertEqual(self.Daily._chunks(days, 3), [
            [self._day(2), self._day(0)], [self._day(3), self._day(3)], [self._day(6), self._day(6)]])

    def test_rejected_metric_is_marked_not_zeroed(self):
        self.rejected = {"page_views_total"}
        self.assertFalse(self._sync(3))
        row = self._rows()[0]
        self.assertFalse(row._has("profile_views"))
        self.assertTrue(row._has("views"))
        totals = self.Daily._range_summary(self.partner, self._day(3), self.last)["facebook"]["totals"]
        self.assertNotIn("profile_views", totals)
        # Si después la métrica falla, no se pierde el dato bueno.
        self.rejected = {"page_media_view"}
        self._sync(0)
        self.assertEqual(self._rows()[0].views, 10)
        self.assertTrue(self._rows()[0]._has("views"))

    @mute_logger(LOGGER)
    def test_expired_token_leaves_days_missing(self):
        self.auth_error = True
        self.assertIn("Error validating access token", self._sync(5)["facebook"])
        self.assertFalse(self._rows())
        self.auth_error = False
        self.assertFalse(self._sync(5))
        self.assertEqual(len(self._rows()), 6)

    @mute_logger(LOGGER)
    def test_instagram_failed_day_stays_missing(self):
        self._use_instagram()
        self.broken_days = {self._day(3)}
        self.posts = [self._ig_post()]
        note = self._sync(5)["instagram"]
        self.assertNotIn("PAGE-TOKEN", note)
        self.assertEqual(self._rows("instagram").mapped("date"), [self._day(i) for i in (0, 1, 2, 4, 5)])
        self.assertEqual(self._rows("instagram")[0].followers, 900)
        self.assertFalse(self._rows("instagram")[1]._has("followers"))
        self.assertTrue(self.Post.search([("external_id", "=", "p1")]), "Un día que falla no bloquea los posts")
        self.broken_days = set()
        self._sync(5)
        self.assertEqual(len(self._rows("instagram")), 6)

    def _ig_post(self, **vals):
        return {"id": "p1", "timestamp": f"{self._day(1)}T15:00:00+0000", "media_type": "VIDEO",
                "media_product_type": "REELS", "permalink": "https://ig/p1", "caption": "Un\nreel", **vals}

    def test_instagram_posts_updated_without_duplicates(self):
        self._use_instagram()
        self.posts = [self._ig_post(), self._ig_post(), self._ig_post(id="old", timestamp="2020-01-01T00:00:00+0000")]
        self._sync(5)
        post = self.Post.search([("partner_id", "=", self.partner.id)])
        self.assertEqual((post.post_type, post.message, post.views), ("reel", "Un reel", 7))
        self._sync(5)
        self.assertFalse([p for p, _params in self.calls if p.endswith("p1/insights")], "Recién consultado")
        post.fetched_at -= timedelta(hours=7)
        self._sync(5)
        self.assertTrue([p for p, _params in self.calls if p.endswith("p1/insights")])
        self.assertEqual(self.Post.search_count([("partner_id", "=", self.partner.id)]), 1)

    def test_facebook_posts_skip_visitors(self):
        post = {"created_time": f"{self._day(1)}T15:00:00+0000", "message": "Oferta", "permalink_url": "https://fb/1",
                "insights": {"data": [
                    {"name": "post_media_view", "values": [{"value": 30}]},
                    {"name": "post_reactions_by_type_total", "values": [{"value": {"like": 2, "love": 1}}]}]},
                "comments": {"data": [], "summary": {"total_count": 4}}}
        self.posts = [{**post, "id": "123_1", "from": {"id": "123"}}, {**post, "id": "123_2", "from": {"id": "999"}}]
        self._sync(5)
        saved = self.Post.search([("partner_id", "=", self.partner.id)])
        self.assertEqual(saved.external_id, "123_1")
        self.assertEqual((saved.views, saved.likes, saved.comments, saved.interactions), (30, 3, 4, 7))
        self.assertEqual(saved.unavailable, "reach,saves,clicks")
        self.assertIn("Alcance", saved.unavailable_label)

    def test_facebook_post_without_reactions_has_no_interactions(self):
        self.posts = [{"id": "123_3", "created_time": f"{self._day(1)}T15:00:00+0000"}]
        self._sync(5)
        self.assertFalse(self.Post.search([("external_id", "=", "123_3")])._has("interactions"))

    def test_deadline_stops_and_later_run_finishes(self):
        self._use_instagram()
        self.assertIn("Se acabó el tiempo", self._sync(5, deadline=time.monotonic() - 1)["instagram"])
        self.assertFalse(self._rows("instagram"))
        self.assertFalse(self._sync(5))
        self.assertEqual(len(self._rows("instagram")), 6)

    def _use_linkedin(self):
        self.env["ir.config_parameter"].sudo().set_str("linkedin.access_token", "LI")
        self.partner.sudo().linkedin_organization = self.env["linkedin.organization"].create(
            {"name": "Org", "account_id": "55"})

    def test_instagram_does_not_starve_other_networks(self):
        """Instagram agota el tiempo: Facebook y LinkedIn ya deben estar guardados."""
        self._use_linkedin()
        self.partner.sudo().instagram_page_id = "ig1"
        clock = MagicMock(side_effect=lambda: 1000 if any("ig1" in path for path, _p in self.calls) else 0)
        with patch("odoo.addons.gl_geniolibre.models.gl_social_metrics.time.monotonic", clock):
            notes = self._sync(29, deadline=60)
        self.assertEqual(list(notes), ["instagram"])
        self.assertEqual(len(self._rows("facebook")), 30)
        self.assertEqual(len(self._rows("linkedin")), 3)
        self.assertEqual(len(self._rows("instagram")), 10, "Lo hecho antes del corte se conserva")

    def test_rejected_instagram_metric_is_asked_once(self):
        self._use_instagram()
        self.rejected = {"profile_views"}
        self.assertFalse(self._sync(29))
        # 1 junta rechazada + 9 sueltas del primer día + 29 días.
        self.assertEqual(len(self._insight_calls()), 39)
        self.assertEqual(len(self._rows("instagram")), 30)
        self.assertFalse(any(row._has("profile_views") for row in self._rows("instagram")))

    def test_report_explains_days_too_old(self):
        self._use_instagram()
        report = self.env["gl.social.reports"].create({
            "partner_id": self.partner.id, "date_start": self._day(111), "date_end": self.last})
        report.action_generate()
        self.assertEqual(len(self._rows("instagram")), 90)
        self.assertIn("22 días son muy antiguos", report.notes)
        self.assertNotIn("faltan", report.notes)

    def test_tiktok_snapshot_and_videos(self):
        self.partner.sudo().write({"facebook_page_id": False, "tiktok_access_token": "TT"})
        self.assertFalse(self._sync(20))
        row = self._rows("tiktok")
        self.assertEqual((row.date, row.followers), (self.last, 77))
        self.assertEqual(self.Post.search([("partner_id", "=", self.partner.id)]).mapped("external_id"), ["v1"])

    def test_linkedin_days_and_both_post_kinds(self):
        self.env["ir.config_parameter"].sudo().set_str("linkedin.access_token", "LI")
        self.partner.sudo().write({
            "facebook_page_id": False,
            "linkedin_organization": self.env["linkedin.organization"].create({"name": "Org", "account_id": "55"}).id,
        })
        self.assertFalse(self._sync(2))
        rows = self._rows("linkedin")
        self.assertEqual(len(rows), 3)
        self.assertEqual((rows[0].views, rows[0].reach, rows[0].followers, rows[0].followers_gained), (20, 8, 42, 3))
        self.assertFalse(rows[0]._has("profile_views"), "Sin permiso: sin dato, no cero")
        posts = self.Post.search([("partner_id", "=", self.partner.id)])
        self.assertEqual(set(posts.mapped("external_id")), {"urn:li:share:1", "urn:li:ugcPost:1"})
        self.assertEqual(set(posts.mapped("views")), {20})

    def test_report_feeds_marketing_intelligence(self):
        self.posts = [{"id": "123_1", "created_time": f"{self._day(1)}T15:00:00+0000", "message": "Oferta",
                       "insights": {"data": [{"name": "post_media_view", "values": [{"value": 3}]}]}}]
        report = self.env["gl.social.reports"].create({
            "partner_id": self.partner.id, "date_start": self._day(9), "date_end": self.last})
        report.action_generate()
        data = json.loads(report.data_json)["facebook"]
        self.assertEqual(data["totals"]["views"], 100)
        self.assertEqual(data["totals"]["reach_daily_average"], 10, "El alcance no se suma entre días")
        self.assertEqual(data["totals"]["followers"], 10, "Los seguidores no se suman")
        self.assertEqual(data["publicaciones"], 1)
        self.assertEqual((data["totals"]["posts_views"], data["totals"]["posts_shares"]), (3, 0))
        self.assertNotIn("posts_likes", data["totals"], "Sin dato no es cero")
        self.assertNotIn("posts_interactions", data["totals"], "Sin dato no es cero")
        self.assertFalse(report.notes)
        self.assertIn("Alcance diario promedio", report.summary_html)
        self.assertIn("Seguidores nuevos", self._rows()[0].unavailable_label)
        research = self.env["gl.marketing.intelligence"].create({
            "name": "Con métricas", "partner_id": self.partner.id, "discovery_sources": "owned"})
        research._run_collection()
        self.assertIn('"views": 100', research.reference_ids.notes)
        self.assertEqual(report.action_open_posts()["domain"][0], ("partner_id", "=", self.partner.id))
        report.data_json = '{"facebook": {"reach": 5}}'
        self.assertFalse(report.summary_html, "Los JSON con otro formato no rompen la ficha")

    def test_report_warns_about_missing_days(self):
        self.rejected = set()
        report = self.env["gl.social.reports"].create({
            "partner_id": self.partner.id, "date_start": self._day(1), "date_end": self.last + timedelta(days=2)})
        report.action_generate()
        self.assertIn("2 días del período todavía no terminan", report.notes)
        self.assertNotIn("faltan", report.notes)
        with self.assertRaises(ValidationError):
            report.date_start = self.last + timedelta(days=9)

    def test_task_user_generates_internal_user_does_not(self):
        report = self.env["gl.social.reports"].create({"partner_id": self.partner.id})
        self.assertEqual((report.date_end - report.date_start).days, 89)
        task_user = new_test_user(self.env, login="gl_social_task",
                                  groups="base.group_user,gl_geniolibre.group_project_task_user")
        report.with_user(task_user).action_generate()
        self.assertEqual(len(self._rows().with_user(task_user)), 90)
        internal = new_test_user(self.env, login="gl_social_internal", groups="base.group_user")
        with self.assertRaises(AccessError):
            report.with_user(internal).action_generate()

    def test_who_can_delete_metrics(self):
        system = new_test_user(self.env, login="gl_social_system", groups="base.group_user,base.group_system")
        task_user = new_test_user(self.env, login="gl_social_nodelete",
                                  groups="base.group_user,gl_geniolibre.group_project_task_user")
        # Administrador de Odoo, aunque no esté en "Tareas: Administrador".
        self.assertFalse(system.has_group("gl_geniolibre.group_project_task_admin"))
        for model in ("gl.social.daily", "gl.social.post", "gl.social.reports"):
            self.assertTrue(self.env[model].with_user(system).has_access("unlink"), model)
            self.assertFalse(self.env[model].with_user(task_user).has_access("unlink"), model)
        self._sync(2)
        self._rows().with_user(system).unlink()
        self.assertFalse(self._rows())

    def test_cron_only_active_marketing_clients(self):
        other = self.partner.copy({"facebook_page_id": "123"})
        other.sudo().facebook_page_access_token = "PAGE-TOKEN"
        self.env["project.project"].create({
            "name": "Marketing", "partner_id": self.partner.id, "project_type": "marketing"})
        with patch.object(type(self.env["ir.cron"]), "_commit_progress", MagicMock(return_value=60.0)), \
                patch.object(type(self.Daily), "_in_scan_window", return_value=True):
            self.Daily._cron_sync_social_metrics()
        self.assertEqual(len(self._rows()), 90)
        self.assertFalse(self.Daily.search([("partner_id", "=", other.id)]))

    def _cron_turn(self, seconds, times, window=None):
        """Un turno de la tarea: `times` es el tiempo que queda tras cada avance."""
        synced = []
        sync = MagicMock(side_effect=lambda partner, *args, **kw: synced.append(partner) or time.sleep(seconds))
        progress = MagicMock(side_effect=times)
        with patch.object(type(self.env["ir.cron"]), "_commit_progress", progress), \
                patch.object(type(self.Daily), "_in_scan_window", side_effect=window or [True] * 9), \
                patch.object(type(self.Daily), "_sync_range", sync):
            self.Daily._cron_sync_social_metrics()
        self.last_progress = progress.call_args
        return synced, progress.call_args_list and progress.call_args_list[0].kwargs["remaining"]

    def _cron_clients(self):
        self.env["project.project"].search([("project_type", "=", "marketing")]).partner_id = False
        clients = self.partner
        for number in range(2):
            clients |= self.partner.copy({"facebook_page_id": f"12{number}"})
        clients.sudo().facebook_page_access_token = "PAGE-TOKEN"
        self.env["project.project"].create([
            {"name": c.name, "partner_id": c.id, "project_type": "marketing"} for c in clients])
        return clients

    def test_cron_continues_where_it_stopped(self):
        clients = self._cron_clients()
        first, pending = self._cron_turn(0, [60.0, 60.0, 0])
        self.assertEqual((len(first), pending), (2, 3))
        second, pending = self._cron_turn(0, [60.0, 60.0])
        self.assertEqual((len(second), pending), (1, 1), "No repite los clientes ya hechos")
        self.assertEqual({c.id for c in first + second}, set(clients.ids))
        self.assertEqual(self._cron_turn(0, [60.0]), ([], 0), "Sin pendientes, Odoo la pasa a mañana")
        for days, client in enumerate(clients, start=1):
            client.social_metrics_scanned_at = datetime.now() - timedelta(days=days)
        synced, _pending = self._cron_turn(0, [60.0] * 4)
        self.assertEqual([c.id for c in synced], clients.ids[::-1], "Primero el escaneo más antiguo")

    def test_cron_stops_when_window_closes(self):
        clients = self._cron_clients()
        self.assertEqual(self._cron_turn(0, [], [False]), ([], []), "De día no hace nada")
        synced, _pending = self._cron_turn(0, [60.0] * 3, [True, True, False])
        self.assertEqual(len(synced), 1)
        self.assertEqual(self.last_progress.kwargs, {"remaining": 0}, "Odoo no debe reintentar hasta mañana")
        report = self.env["gl.social.reports"].create({"partner_id": synced[0].id})
        self.assertTrue(report.last_scan_at)
        synced[0].social_metrics_scanned_at = datetime.now() - timedelta(days=1)
        following, _pending = self._cron_turn(0, [60.0] * 4)
        self.assertEqual(following[-1], synced[0], "Los que faltaron van primero")
        self.assertEqual({c.id for c in following}, set(clients.ids))

    def test_scan_window_uses_admin_timezone(self):
        self.env.ref("base.user_admin").tz = "America/Lima"
        for utc, expected in (("02:59", False), ("03:00", True), ("03:54", True), ("03:55", False), ("17:00", False)):
            with freeze_time(f"2027-01-15 {utc}:00"):
                self.assertEqual(self.Daily._in_scan_window(), expected, utc)

    def test_cron_client_out_of_time(self):
        clients = self._cron_clients()
        synced, _pending = self._cron_turn(0.02, [60.0, 0.001])
        self.assertEqual(len(synced), 2)
        self.assertTrue(synced[0].social_metrics_scanned_at)
        self.assertFalse(synced[1].social_metrics_scanned_at, "Quedó a medias: repite con un turno entero")
        synced, _pending = self._cron_turn(0.02, [0.001, 0])
        self.assertTrue(synced[0].social_metrics_scanned_at, "Con un turno entero no bloquea a los demás")
        self.assertEqual(len(clients.filtered("social_metrics_scanned_at")), 2)

    def test_cron_scheduled_at_ten_pm_local(self):
        self.env.ref("base.user_admin").tz = "America/Lima"
        self.Daily._schedule_social_metrics_cron()
        cron = self.env.ref("gl_geniolibre.ir_cron_sync_social_metrics")
        self.assertEqual((cron.nextcall.hour, cron.nextcall.minute), (3, 0), "22:00 en Lima son las 03:00 UTC")
        self.assertGreater(cron.nextcall, datetime.now(timezone.utc).replace(tzinfo=None))

    def test_linkedin_followers_are_not_added_between_blocks(self):
        merged = merge_final_linkedin_data([
            {"totals": {"page_followers": 100, "page_views_total": 5}},
            {"totals": {"page_followers": 101, "page_views_total": 6}}])
        self.assertEqual(merged["totals"], {"page_followers": 101, "page_views_total": 11})
