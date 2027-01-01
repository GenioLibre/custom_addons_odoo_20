# -*- coding: utf-8 -*-
"""Histórico diario: pedir solo lo que falta y no convertir fallos en ceros."""
import importlib.util
import json
import re
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qsl, unquote, urlsplit

import requests
from freezegun import freeze_time

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase, new_test_user
from odoo.tools import mute_logger
from odoo.tools.misc import file_path

from ..models.gl_social_metrics import META_TZ
from ..models.gl_social_reports import change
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
        path = re.sub(r"^12\d/", "123/", parts.path.split("/", 2)[-1])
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

    def _connect_tiktok(self, issued_ago):
        self.partner.sudo().write({
            "facebook_page_id": False, "tiktok_access_token": "OLD", "tiktok_refresh_token": "R1",
            "tiktok_issued_at": int(time.time()) - issued_ago, "tiktok_expires_in": 86400,
            "tiktok_avatar_url": "https://p16.tiktokcdn.com/viejo"})
        self.renewals = []

        def renew(url, data=None, **kw):
            self.renewals.append(data["refresh_token"])
            return self.renewal
        self.renewal = FakeResponse({
            "access_token": "NEW", "expires_in": 86400, "refresh_expires_in": 9, "refresh_token": "R2"})
        self.startPatcher(patch("odoo.addons.gl_geniolibre.models.res_partner.requests.post", renew))
        fake = self._request

        def request(method, url, headers=None, params=None, **kw):
            if headers["Authorization"] != "Bearer NEW" and self.rejects_old:
                return FakeResponse({"error": {"code": "access_token_invalid", "message": "The access token is invalid"}}, 401)
            if "avatar_url" in (params or {}).get("fields", ""):
                return FakeResponse({"data": {"user": {
                    "display_name": "Tithor", "avatar_url": "https://p16.tiktokcdn.com/nuevo"}}})
            return fake(method, url, headers=headers, params=params, **kw)
        self.startPatcher(patch("requests.request", request))
        self.rejects_old = True

    def test_tiktok_expired_token_is_renewed_before_use(self):
        self._connect_tiktok(issued_ago=90000)
        self.assertFalse(self._sync(2))
        partner = self.partner.sudo()
        self.assertEqual(self.renewals, ["R1"], "Una sola renovación")
        self.assertEqual((partner.tiktok_access_token, partner.tiktok_refresh_token), ("NEW", "R2"))
        self.assertEqual(partner.tiktok_avatar_url, "https://p16.tiktokcdn.com/nuevo", "La foto también se renueva")
        self.assertEqual(self._rows("tiktok").followers, 77)

    def test_tiktok_rejected_token_is_renewed_although_not_expired(self):
        self._connect_tiktok(issued_ago=60)
        self.assertFalse(self._sync(2))
        self.assertEqual(self.renewals, ["R1"])
        self.rejects_old = False
        self.partner.sudo().write({"tiktok_access_token": "OLD"})
        self.assertFalse(self._sync(2))
        self.assertEqual(self.renewals, ["R1"], "Un token bueno no se toca")

    @mute_logger(LOGGER)
    def test_tiktok_refused_renewal_is_explained(self):
        self._connect_tiktok(issued_ago=90000)
        self.renewal = FakeResponse({"error": "invalid_grant", "error_description": "Refresh token is invalid"})
        self.assertIn("Vuelve a conectar la cuenta", self._sync(2)["tiktok"])
        self.assertEqual(self.partner.sudo().tiktok_refresh_token, "R1", "No se borra nada")

    def test_tiktok_renew_button_refreshes_avatar(self):
        self._connect_tiktok(issued_ago=60)
        action = self.partner.sudo().tiktok_renew_token()
        self.assertEqual(action["params"]["type"], "success")
        self.assertEqual(self.partner.tiktok_nickname, "Tithor")
        self.assertIn("nuevo", self.partner.tiktok_avatar_proxy_url)

    def test_tiktok_column_uses_its_videos(self):
        self.partner.sudo().write({"facebook_page_id": False, "tiktok_access_token": "TT"})
        self._sync(5)
        report = self.env["gl.social.reports"].create({
            "partner_id": self.partner.id, "date_start": self._day(5), "date_end": self.last})
        report.action_generate()
        html = str(report.summary_html)
        self.assertRegex(html, r">Visualizaciones</th><td[^>]*>50<br/?><small[^>]*>de sus publicaciones")
        self.assertRegex(html, r">Me gusta</th><td[^>]*>4<br/?>")
        self.assertNotIn("Visualizaciones de publicaciones", html, "No se repite abajo")
        self.assertNotIn("Guardados", html, "TikTok no los da")

    def test_followers_change_is_against_the_previous_close(self):
        def save(ago, followers):
            self.Daily._store_days(self.partner.sudo(), "tiktok", {self._day(ago): {"followers": followers}},
                                   self._day(ago), self._day(ago))

        def totals():
            return self.Daily._range_summary(self.partner, self._day(9), self.last)["tiktok"]["totals"]
        save(5, 120)
        self.assertNotIn("followers", totals(), "Muy lejos de la fecha final")
        save(2, 128)
        self.assertEqual(totals()["followers"], 128, "Faltó una noche: el día más cercano")
        save(0, 130)
        save(0, 999)
        self.assertEqual(totals()["followers"], 130, "La primera lectura del día no se pisa")
        self.assertNotIn("followers_change", totals(), "Empezó a guardarse a mitad del período")
        save(9, 110)
        self.assertEqual(totals()["followers_change"], 20)
        save(10, 100)
        self.assertEqual(totals()["followers_change"], 30)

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
        report = self.env["gl.social.reports"].create({
            "partner_id": self.partner.id, "date_start": self._day(89), "date_end": self.last})
        self.assertFalse(report.month)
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

    # ---- Reporte por mes -------------------------------------------------
    def _month_report(self, today, **vals):
        """Resumen creado con la fecha de hoy puesta en `today`."""
        self.startPatcher(freeze_time(today))
        return self.env["gl.social.reports"].create({"partner_id": self.partner.id, **vals})

    def test_month_defaults_and_saving_never_asks_the_network(self):
        report = self._month_report("2026-12-28 15:00:00")
        self.assertEqual((report.month, report.compare_month), ("2026-11", "2026-10"))
        self.assertEqual((str(report.date_start), str(report.date_end)), ("2026-11-01", "2026-11-30"))
        self.assertIn("Toca Obtener Datos", report.notes)
        report.action_generate()
        self.assertEqual(len(self._rows()), 61, "Solo los dos meses elegidos")
        self.assertNotIn("faltan", report.notes or "")
        html = report.summary_html
        self.assertIn("Noviembre 2026, comparado con Octubre 2026", html)
        self.assertRegex(str(html), r"300<br/?><small[^>]*>antes 310</small>")
        self.assertIn("▼ 3.2 %", html)
        self.assertLess(str(html).index("Gris: cambió"), str(html).index("<table"), "La nota va arriba")
        self.calls.clear()
        # Otro mes: se rehace al guardar, con lo guardado.
        report.month = "2026-10"
        self.assertEqual((report.compare_month, str(report.date_end)), ("2026-09", "2026-10-31"))
        self.assertEqual(json.loads(report.data_json)["facebook"]["totals"]["views"], 310)
        self.assertIn("Sin comparación, porque faltan días en uno de los dos meses: Facebook", report.notes)
        self.assertNotIn("antes", report.summary_html)
        report.compare_month = False
        self.assertNotIn("comparado", report.summary_html)
        self.assertNotIn("Gris", report.summary_html)
        self.assertFalse(self.calls)

    def test_current_month_is_compared_with_the_same_days(self):
        report = self._month_report("2026-12-28 15:00:00", month="2026-12")
        report.action_generate()
        self.assertIn("Preliminar: Diciembre 2026 todavía no termina. Datos hasta el 27/12/2026", report.notes)
        self.assertIn("Noviembre 2026 (1 al 27)", report.summary_html)
        self.assertEqual(json.loads(report.report_json)["compare"]["totals"]["facebook"]["views"], 270)

    def test_change_text(self):
        self.assertEqual(change("views", 150, 100), {"before": 100, "text": "▲ 50.0 %", "trend": "up"})
        self.assertEqual(change("cpc", 2, 1)["trend"], "down", "Más caro no es mejor")
        self.assertEqual(change("spend", 2, 1)["trend"], "")
        self.assertEqual(change("ctr", 1.5, 1.0)["text"], "▲ 0.50 puntos")
        self.assertEqual(change("views", 5, 0), {"before": 0, "text": "", "trend": ""}, "Desde cero no hay porcentaje")
        self.assertEqual(change("views", 5, 5)["text"], "igual")
        self.assertIsNone(change("views", None, 5))

    # ---- Tarea nocturna --------------------------------------------------
    def _night(self, times=None, window=None):
        progress = MagicMock(side_effect=times) if times else MagicMock(return_value=60.0)
        with patch.object(type(self.env["ir.cron"]), "_commit_progress", progress), \
                patch.object(type(self.Daily), "_in_scan_window", side_effect=window or [True] * 20):
            self.Daily._cron_sync_social_metrics()
        return progress

    def _cron_clients(self):
        self.env["gl.social.reports"].search([]).active = False
        clients = self.partner
        for number in range(2):
            clients |= self.partner.copy({"facebook_page_id": f"12{number}"})
        clients.sudo().facebook_page_access_token = "PAGE-TOKEN"
        # Agregados a mano hace tiempo: un reporte viejo, sin mes.
        self.env["gl.social.reports"].create([
            {"partner_id": c.id, "date_start": "2026-01-01", "date_end": "2026-01-31"} for c in clients])
        return clients

    def _reports(self):
        return self.env["gl.social.reports"].search([("partner_id", "in", self.clients.ids)])

    def test_night_only_saves_followers(self):
        self._use_instagram()
        self.clients = self._cron_clients()
        self.startPatcher(freeze_time("2027-01-02 03:10:00"))
        for report in self._reports():
            report.write({"month": "2026-11", "extras_json": json.dumps({
                "2026-11-01_2026-11-30": {"obtained_at": "2026-12-10 03:00:00", "problems": []}})})
        self.calls.clear()
        self._night()
        row = self._rows("instagram")
        self.assertEqual((str(row.date), row.followers > 0), ("2027-01-01", True), "A las 22:10 del 1 de enero")
        self.assertFalse(row._has("views"))
        self.assertFalse(self._insight_calls(), "Ni días ni publicaciones")
        self.assertLessEqual(len(self.calls), 3)
        self.assertTrue(self.partner.social_metrics_scanned_at)
        # Ese día aún cuenta como pendiente, y al pedirlo conserva los seguidores.
        followers = row.followers
        self.startPatcher(freeze_time("2027-01-03 15:00:00"))
        self.assertIn(row.date, self.Daily._pending_days(self.partner, "instagram", row.date, row.date))
        self.assertEqual(self.Daily._range_summary(self.partner, row.date, row.date)["instagram"]["dias_con_datos"], 0)
        self.Daily._sync_range(self.partner, row.date, row.date)
        self.assertTrue(row._has("views"))
        self.assertEqual(row.followers, followers)

    def test_monthly_report_once_from_day_four(self):
        self.clients = self._cron_clients()
        Report = self.env["gl.social.reports"]
        with freeze_time("2027-01-04 03:10:00"):  # 3 de enero en Lima.
            self.assertEqual(Report._last_closed_month(3), "2026-11")
        with freeze_time("2027-01-05 03:10:00"):
            self._night()
            reports = self._reports()
            self.assertEqual(len(reports), 3)
            self.assertEqual(set(reports.mapped("month")), {"2026-12"})
            self.assertTrue(all(reports.mapped("report_generated")))
        with freeze_time("2027-01-06 03:10:00"):
            self.calls.clear()
            self._night()
            self.assertFalse(self._insight_calls(), "Ya hecho, no se repite")
        self.assertEqual(self._reports(), reports)

    def test_preliminary_report_is_finished_at_month_close(self):
        self.clients = self.partner
        self.env["project.project"].create({
            "name": "Marketing", "partner_id": self.partner.id, "project_type": "marketing"})
        with freeze_time("2026-12-28 15:00:00"):
            report = self.env["gl.social.reports"].create({"partner_id": self.partner.id, "month": "2026-12"})
            report.action_generate()
        with freeze_time("2027-01-05 03:10:00"):
            self.assertTrue(report.needs_data)
            self.env["gl.social.reports"]._monthly_generate(self.partner, time.monotonic() + 60)
        self.assertEqual(self._reports(), report)
        self.assertNotIn("Preliminar", report.notes or "")
        self.assertEqual(json.loads(report.data_json)["facebook"]["totals"]["views"], 310)

    def test_incomplete_monthly_report_is_retried_a_few_nights(self):
        self.clients = self.partner
        Report = self.env["gl.social.reports"]
        with freeze_time("2027-01-05 03:10:00"):
            report = Report.create({"partner_id": self.partner.id, "month": "2026-10"})
            Report._monthly_generate(self.partner, time.monotonic() - 1)
            self.assertEqual(report.month, "2026-12", "El mes nuevo se muestra solo")
            self.assertTrue(report._month_state("2026-12")["problems"])
            tonight = datetime.now() - timedelta(hours=12)
            self.assertFalse(Report._monthly_due(self.partner, tonight), "No insiste la misma noche")
        with freeze_time("2027-01-06 03:10:00"):
            tonight = datetime.now() - timedelta(hours=12)
            self.assertTrue(Report._monthly_due(self.partner, tonight))
            report.month = "2026-11"
            Report._monthly_generate(self.partner, time.monotonic() - 1)
            self.assertEqual(report.month, "2026-11", "Un reintento no cambia el mes elegido")
            self.assertEqual(report._month_state("2026-12")["tries"], 2)
            extras = report._extras()
            extras["2026-12-01_2026-12-31"].update(tries=5, obtained_at="2027-01-05 03:00:00")
            report.extras_json = json.dumps(extras)
            self.assertFalse(Report._monthly_due(self.partner, tonight))
        self.assertEqual(self._reports(), report)

    def test_one_record_shows_any_month(self):
        report = self._month_report("2026-12-28 15:00:00")
        self.assertTrue(report.needs_data)
        report.action_generate()
        self.assertFalse(report.needs_data, "Mes completo: no hace falta pedir nada")
        november = report.data_json
        report.month = "2026-12"
        self.assertTrue(report.needs_data)
        self.assertFalse(report.generated_at)
        report.action_generate()
        self.assertTrue(report.needs_data, "Mes en curso: se puede pedir otra vez")
        self.startPatcher(freeze_time("2026-12-30 15:00:00"))
        self.calls.clear()
        with Form(report) as form:
            form.month = "2026-11"
            self.assertEqual(form.compare_month, "2026-10")
            self.assertEqual(form.data_json, november, "Se ve antes de guardar")
            form.month = "2026-12"
            self.assertIn("Datos hasta el 27/12/2026", form.notes, "Lo de la última vez")
            form.month = "2026-11"
        self.assertFalse(self.calls, "Cambiar de mes no consulta a las redes")
        self.assertEqual((report.data_json, report.needs_data), (november, False))
        self.assertEqual(str(report.generated_at), "2026-12-28 15:00:00")
        with self.assertRaisesRegex(ValidationError, "ya está en Métricas Sociales"):
            report.copy()
        report.active = False
        with self.assertRaisesRegex(ValidationError, "archivado"):
            self.env["gl.social.reports"].create({"partner_id": self.partner.id})

    def test_migration_joins_the_months(self):
        self.startPatcher(freeze_time("2026-12-28 15:00:00"))
        Report = self.env["gl.social.reports"]
        first = Report.create({"partner_id": self.partner.id, "month": "2026-10"})
        first.action_generate()
        partner = self.partner.copy({"facebook_page_id": "123"})
        partner.sudo().facebook_page_access_token = "PAGE-TOKEN"
        other = Report.create({"partner_id": partner.id, "month": "2026-11"})
        other.action_generate()
        self.env.flush_all()
        self.env.cr.execute("UPDATE gl_social_reports SET partner_id = %s WHERE id = %s", [self.partner.id, other.id])
        self.env.invalidate_all()
        path = file_path("gl_geniolibre/migrations/20.0.1.12.0/post-migration.py")
        spec = importlib.util.spec_from_file_location("gl_one_report", path)
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        script.migrate(self.env.cr, "20.0.1.11.9")
        self.env.invalidate_all()
        self.assertEqual((first.active, other.active), (False, True))
        self.assertTrue(other._month_state("2026-10")["obtained_at"])
        other.month = "2026-10"
        self.assertTrue(other.generated_at)

    def test_cron_only_clients_added_by_hand(self):
        self.clients = added, archived, never = self._cron_clients()
        Report = self.env["gl.social.reports"]
        Report.search([("partner_id", "=", archived.id)]).action_archive()
        Report.search([("partner_id", "=", never.id)]).unlink()
        self.env["project.project"].create([
            {"name": c.name, "partner_id": c.id, "project_type": "marketing"} for c in self.clients])
        self._night()
        self.assertTrue(added.social_metrics_scanned_at)
        self.assertFalse((archived | never).filtered("social_metrics_scanned_at"))
        self.assertEqual(self._reports().partner_id, added)
        self.assertEqual(len(self._reports()), 1)

    def test_cron_continues_where_it_stopped(self):
        self.clients = self._cron_clients()

        def done():
            return len(self._reports().filtered("month"))
        progress = self._night([60.0, 60.0, 0])
        self.assertEqual(progress.call_args_list[0].kwargs["remaining"], 6, "3 revisiones y 3 reportes")
        self.assertEqual(len(self.clients.filtered("social_metrics_scanned_at")), 2)
        # Con poco tiempo no empieza un reporte: abre otro turno.
        self._night([60.0, 10.0])
        self.assertEqual(len(self.clients.filtered("social_metrics_scanned_at")), 3)
        self.assertEqual(done(), 0)
        self._night([60.0, 60.0, 60.0, 0])
        self.assertEqual((done(), len(self._reports())), (3, 3))
        self.assertEqual(self._night().call_args_list[0].kwargs["remaining"], 0, "Nada más hasta mañana")

    def test_cron_stops_when_window_closes(self):
        self.clients = self._cron_clients()
        self.assertFalse(self._night(window=[False]).called, "De día no hace nada")
        progress = self._night(window=[True, True, False])
        self.assertEqual(len(self.clients.filtered("social_metrics_scanned_at")), 1)
        self.assertEqual(progress.call_args.kwargs, {"remaining": 0}, "Odoo no debe reintentar hasta mañana")

    def test_scan_window_uses_admin_timezone(self):
        self.env.ref("base.user_admin").tz = "America/Lima"
        for utc, expected in (("02:59", False), ("03:00", True), ("03:54", True), ("03:55", False), ("17:00", False)):
            with freeze_time(f"2027-01-15 {utc}:00"):
                self.assertEqual(self.Daily._in_scan_window(), expected, utc)

    def test_cron_scheduled_at_ten_pm_local(self):
        self.env.ref("base.user_admin").tz = "America/Lima"
        self.Daily._schedule_social_metrics_cron()
        cron = self.env.ref("gl_geniolibre.ir_cron_sync_social_metrics")
        self.assertEqual((cron.nextcall.hour, cron.nextcall.minute), (3, 0), "22:00 en Lima son las 03:00 UTC")
        self.assertGreater(cron.nextcall, datetime.now(timezone.utc).replace(tzinfo=None))
