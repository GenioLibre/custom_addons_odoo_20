# -*- coding: utf-8 -*-
"""Reporte de Marketing desde lo guardado: anuncios por día, corte pagado, imágenes y PDF."""
import base64
import io
import json
import re
from datetime import date, timedelta
from types import SimpleNamespace as NS
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

from freezegun import freeze_time
from markupsafe import Markup
from PIL import Image

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user
from odoo.tools import mute_logger

from ..services.report_text import report_text
from ..models.gl_social_metrics import _facebook_paid_values, _instagram_paid_views, download_picture
from ..models.project_marketing import META_SYSTEM_USER_TOKEN_KEY
from .test_project_marketing_flow import FakeResponse

MESSAGES = "onsite_conversion.messaging_conversation_started_7d"


class FakePicture(FakeResponse):
    def __init__(self, content):
        super().__init__({}, 200)
        self.body = content

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_content(self, size):
        yield self.body


def picture(fmt="WEBP", mode="RGBA"):
    output = io.BytesIO()
    Image.new(mode, (900, 600), (200, 30, 30, 128) if mode == "RGBA" else (200, 30, 30)).save(output, fmt)
    return output.getvalue()


@tagged("post_install", "-at_install")
class TestMarketingReport(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        icp = cls.env["ir.config_parameter"].sudo()
        icp.set_str("gl_facebook.api_version", "v26.0")
        icp.set_str(META_SYSTEM_USER_TOKEN_KEY, "SYSTEM-TOKEN")
        cls.Ads = cls.env["gl.ads.daily"]
        cls.last = cls.env["gl.social.daily"]._last_closed_day()
        cls.partner = cls.env["res.partner"].create({
            "name": "Cliente anuncios",
            "facebook_ad_account": cls.env["facebook.ad.account"].create({"name": "Cuenta", "account_id": "55"}).id,
        })

    def setUp(self):
        super().setUp()
        self.calls = []
        self.reject_filter = False
        self.reach_error = False
        self.startPatcher(patch("requests.request", self._request))

    def _day(self, ago):
        return self.last - timedelta(days=ago)

    def _request(self, method, url, params=None, headers=None, **kw):
        parts = urlsplit(url)
        params = {**dict(parse_qsl(parts.query)), **(params or {})}
        self.assertTrue(kw.get("timeout"), "Toda llamada necesita timeout")
        if parts.netloc == "img.example.com":
            return FakePicture(picture())
        path = parts.path.split("/", 2)[-1]
        self.calls.append((path, params))
        if path.endswith("/ads"):
            return FakeResponse({"data": [
                {"name": "Anuncio uno", "creative": {"image_url": "https://img.example.com/a.webp"}}]})
        self.assertEqual(path, "act_55/insights")
        if self.reject_filter and "filtering" in params:
            return FakeResponse({"error": {"message": "bad filter", "code": 100}}, 400)
        if "time_increment" not in params:
            if self.reach_error:
                return FakeResponse({"error": {"message": "rate limit", "code": 17}}, 400)
            level = params["level"]
            return FakeResponse({"data": [{
                "campaign_id": "c1", "adset_id": "s1", "reach": {"account": 150, "campaign": 120, "adset": 80}[level],
                "frequency": "1.5"}]})
        period = json.loads(params["time_range"])
        rows = []
        for ago in (0, 1, 40):
            day = str(self._day(ago))
            if period["since"] <= day <= period["until"]:
                rows += [{
                    "date_start": day, "adset_id": adset, "adset_name": f"Conjunto {adset}", "campaign_id": "c1",
                    "campaign_name": "Campaña", "account_currency": "USD", "spend": "10.5", "impressions": "1000",
                    "clicks": "20", "actions": [{"action_type": MESSAGES, "value": "3"}],
                } for adset in ("s1", "s2")]
        return FakeResponse({"data": rows})

    def _report(self, ago_from=9, **vals):
        return self.env["gl.social.reports"].create({
            "partner_id": self.partner.id, "date_start": self._day(ago_from), "date_end": self.last, **vals})

    # ---- Meta Ads ------------------------------------------------------
    def test_meta_ads_days_are_saved_once(self):
        self.assertFalse(self.Ads._sync_ads(self.partner, self._day(44), self.last))
        self.assertEqual(self.Ads.search_count([("partner_id", "=", self.partner.id), ("level", "=", "account")]), 45)
        self.assertEqual(self.Ads.search_count([("partner_id", "=", self.partner.id), ("level", "=", "adset")]), 6)
        self.calls.clear()
        # Lo ya cerrado, aunque no tenga anuncios, no se vuelve a pedir.
        self.Ads._sync_ads(self.partner, self._day(44), self._day(12))
        self.assertFalse(self.calls)
        # Lo reciente sí, y no se duplica.
        self.Ads._sync_ads(self.partner, self._day(44), self.last)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.Ads.search_count([("partner_id", "=", self.partner.id), ("level", "=", "adset")]), 6)

    def test_meta_ads_report_over_thirty_days(self):
        report = self._report(44)
        report.action_generate()
        data = json.loads(report.report_json)["meta_ads_data"]
        self.assertEqual(len(data["campaigns"]), 1, "Una campaña sale una sola vez aunque haya varios tramos")
        summary = data["summary"]
        self.assertEqual((summary["spend"], summary["impressions"], summary["clicks"]), (63.0, 6000, 120))
        self.assertEqual((summary["total_campaigns"], summary["total_conversaciones"]), (1, 18))
        self.assertEqual((summary["reach"], summary["account_currency"]), (150, "USD"))
        self.assertEqual((summary["ctr"], summary["cpc"], summary["cpm"], summary["cpp"]), (2.0, 0.53, 10.5, 0.42))
        self.assertEqual(data["campaigns"][0]["reach"], 120)
        self.assertEqual({a["adset_id"]: a["reach"] for a in data["adsets"]}, {"s1": 80, "s2": None})
        self.assertIn("USD", report.summary_html)

    @mute_logger("odoo.addons.gl_geniolibre.models.gl_ads_metrics")
    def test_rejected_status_filter_still_brings_ads(self):
        self.reject_filter = True
        self.assertFalse(self.Ads._sync_ads(self.partner, self._day(3), self.last))
        self.assertTrue(self.Ads.search_count([("partner_id", "=", self.partner.id), ("level", "=", "adset")]))

    def test_failed_reach_is_a_dash_not_zero(self):
        self.reach_error = True
        report = self._report()
        report.action_generate()
        self.assertIsNone(json.loads(report.report_json)["meta_ads_data"]["summary"]["reach"])
        self.assertIn("sin alcance del período", report.notes)
        self.assertEqual(report._printable_report()["meta_ads_data"]["summary"]["reach"], "—")

    # ---- Google Ads ----------------------------------------------------
    def test_google_ads_by_campaign_and_keyword(self):
        self.partner.write({
            "facebook_ad_account": False,
            "google_ads_account": self.env["google.ads.account"].create({"name": "G", "account_id": "123-456"}).id,
        })
        metrics = NS(impressions=200, clicks=10, cost_micros=5_000_000, interactions=20, conversions=2.0,
                     all_conversions=4.0)
        queries = []

        def search(_self, partner, query):
            queries.append(query)
            keyword = NS(criterion_id=9, keyword=NS(text="zapatos"))
            return [NS(
                segments=NS(date=str(self._day(ago))), customer=NS(currency_code="PEN"),
                campaign=NS(id=7, name="Búsqueda"), ad_group=NS(id=group), ad_group_criterion=keyword, metrics=metrics,
            ) for ago in (0, 1) for group in ((1, 2) if "keyword_view" in query else (1,))]

        with patch.object(type(self.Ads), "_google_search", search):
            report = self._report()
            report.action_generate()
        self.assertEqual(self.Ads._ads_account(self.partner, "google_ads"), "123456")
        self.assertEqual(len(queries), 2)
        data = json.loads(report.report_json)["google_ads_data"]
        self.assertEqual(data["summary"], {
            "total_campaigns": 1, "account_currency": "PEN", "impressions": 400, "clicks": 20, "spend": 10.0,
            "ctr": 5.0, "cpc": 0.5, "conversions": 8.0, "cost_per_conversion": 1.25})
        self.assertEqual(data["campaigns"][0]["conversion_rate"], 10.0)
        self.assertEqual((data["campaigns"][0]["ctr"], data["campaigns"][0]["interaction_rate"]), (0.05, 0.1))
        # La misma palabra en dos grupos es una sola línea, y no infla el total del día.
        self.assertEqual([(k["keyword"], k["clicks"]) for k in data["keywords_summary"]], [("zapatos", 40)])
        totals = self.Ads.search([("partner_id", "=", self.partner.id), ("level", "=", "account")])
        self.assertEqual(sum(totals.mapped("spend")), 10.0)

    # ---- Corte pagado e imágenes ---------------------------------------
    @mute_logger("odoo.addons.gl_geniolibre.models.gl_social_metrics")
    def test_facebook_paid_formats(self):
        day = "2026-12-01T08:00:00+0000"
        entries = [{"value": 7, "end_time": day, "is_from_ads": "0"}, {"value": 3, "end_time": day, "is_from_ads": "1"}]
        self.assertEqual(_facebook_paid_values([{"values": entries}]), {day: 3})
        self.assertEqual(_facebook_paid_values([{"values": entries[:1]}]), {})
        nested = [{"values": [{"end_time": day, "value": [{"is_from_ads": True, "value": 4}]}]}]
        self.assertEqual(_facebook_paid_values(nested), {day: 4})
        # Sin la marca del corte no se inventa un cero.
        self.assertIsNone(_facebook_paid_values([{"values": [{"value": 10, "end_time": day}]}]))
        self.assertIsNone(_facebook_paid_values([]))

    def test_instagram_paid_formats(self):
        def item(value, results):
            return [{"name": "views", "total_value": {"value": value, "breakdowns": [{"results": results}]}}]
        ad, post = ({"dimension_values": [k], "value": v} for k, v in (("AD", 4), ("POST", 6)))
        self.assertEqual(_instagram_paid_views(item(10, [ad, post])), 4)
        self.assertEqual(_instagram_paid_views(item(6, [post])), 0)
        self.assertEqual(_instagram_paid_views([{"name": "views", "total_value": {"value": 0}}]), 0)
        self.assertIsNone(_instagram_paid_views([{"name": "views", "total_value": {"value": 5}}]))

    def test_organic_views_need_both_numbers(self):
        vals = {"partner_id": self.partner.id, "network": "facebook", "fetched_at": "2026-12-01", "views": 10}
        known = self.env["gl.social.daily"].create({**vals, "date": "2026-12-01", "views_paid": 4})
        unknown = self.env["gl.social.daily"].create({**vals, "date": "2026-12-02", "unavailable": "views_paid"})
        self.assertEqual((known + unknown).mapped("views_organic"), [6, 0])
        self.assertIn("Visualizaciones pagadas", unknown.unavailable_label)

    @mute_logger("odoo.addons.gl_geniolibre.models.gl_social_metrics")
    def test_pictures_are_small_jpegs(self):
        with Image.open(io.BytesIO(download_picture("https://img.example.com/a.webp"))) as copy:
            self.assertEqual((copy.format, max(copy.size)), ("JPEG", 480))
        with patch("requests.request", lambda *a, **kw: FakePicture(b"no soy una imagen")):
            self.assertIsNone(download_picture("https://img.example.com/x"))
        self.assertIsNone(download_picture("http://img.example.com/a.webp"))
        self.assertIsNone(download_picture(None))

    # ---- PDF -----------------------------------------------------------
    def _all_networks(self):
        """Datos guardados de las cuatro redes, sin pedir nada a internet."""
        self.partner.sudo().write({"facebook_page_id": "1", "instagram_page_id": "2", "tiktok_access_token": "T",
                                   "facebook_page_access_token": "P", "id_linkedin_organization": "9"})
        self.env["ir.config_parameter"].sudo().set_str("linkedin.access_token", "L")
        self.env["gl.social.daily"].create([{
            "partner_id": self.partner.id, "network": network, "date": self._day(ago), "fetched_at": "2026-12-20",
            "views": 100, "views_paid": 40, "interactions": 10, "followers": 500 - ago, "profile_views": 3,
            "followers_gained": 2,
        } for network in ("facebook", "instagram", "tiktok", "linkedin") for ago in (0, 1)])
        jpeg = download_picture("https://img.example.com/a.webp")

        self.env["gl.social.post"].create([{
            "partner_id": self.partner.id, "network": network, "external_id": f"{network}{i}",
            "published_at": self._day(1), "post_type": kind, "message": f"Post {network}", "fetched_at": "2026-12-20",
            "views": 50 * (i + 1), "reach": 30, "likes": 5, "comments": 1, "shares": 1, "interactions": 7,
            "url": "https://example.com", "image": base64.b64encode(jpeg).decode(),
            "unavailable": "reach" if i else False,
        } for network, kind in (("facebook", "photo"), ("instagram", "reel"), ("tiktok", "video"),
                                ("linkedin", "Imagen")) for i in range(7)])
        extras = {"instagram": {"reach": 321, "accounts_engaged": 12, "media_count": 80}, "tiktok": {"likes_count": 99}}
        Daily = type(self.env["gl.social.daily"])
        self.startPatcher(patch.object(Daily, "_sync_range", lambda *a, **kw: {}))
        self.startPatcher(patch.object(
            Daily, "_fetch_range_extras", lambda _self, partner, network, *a: extras.get(network, {})))

    def test_pdf_from_saved_data(self):
        self._all_networks()
        report = self._report()
        report.action_generate()
        data = json.loads(report.report_json)
        facebook = data["facebook_data"]
        self.assertEqual(facebook["totals"]["page_media_view"], 200)
        self.assertEqual((facebook["totals"]["views_organic"], facebook["totals"]["views_paid"]), (120, 80))
        self.assertEqual(facebook["totals"]["engagement_rate"], 10.0)
        self.assertIsNone(facebook["totals"]["followers_diff"], "Sin el cierre anterior ni el comienzo no hay cambio")
        self.assertEqual([p["views"] for p in facebook["top_posts"]], [350, 300, 250, 200, 150])
        self.assertEqual(facebook["post_type_summary"]["photo"]["posts"], 7)
        self.assertEqual(data["instagram_data"]["totals"]["reach"], 321)
        # Alcance por tipo: promedio de los posts con dato, nunca la suma.
        reel = data["instagram_data"]["summary_by_type"]["REEL"]
        self.assertEqual((reel["posts"], reel["reach_posts"], reel["reach_average"]), (7, 1, 30))
        self.assertNotIn("reach", reel)
        self.assertEqual(data["linkedin_data"]["totals"]["page_impressions"], 1406)
        self.assertEqual(data["tiktok_data"]["resumen"]["total_views"], 1400)

        action = report.with_context(discard_logo_check=True).action_print_report()
        self.assertEqual(action["report_name"], "gl_geniolibre.gl_social_report_template")
        html = self.env["ir.actions.report"]._render_qweb_html(action["report_name"], report.ids)[0].decode()
        for text in ("Alcance promedio por post", "con dato)", "mk-facebook", "mk-instagram", "mk-tiktok", "mk-linkedin", "mk-meta-ads",
                     "Vistas orgánicas", "Conjunto s1", "1. Anuncio uno", "data:image/jpeg;base64,", "—"):
            self.assertIn(text, html)
        self.assertNotIn('alt="Logo"', html, "Sin logo del cliente no se pone otro")
        self.partner.image_1920 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
        # El mismo diseño lo usa Publicaciones Pagas, solo con Meta Ads.
        paid = {**data, "report_period": {"since": "2026-11-01", "until": "2026-12-05"},
                **{f"{key}_data": False for key in ("facebook", "instagram", "tiktok", "linkedin", "google_ads")}}
        html = self.env["ir.actions.report"]._render_qweb_html(
            "gl_geniolibre.gl_print_marketing_report", [], data={"data": paid})[0].decode()
        text = " ".join(re.sub(r"<[^>]+>", "", html).split())
        self.assertIn("Del 1 de noviembre de 2026 al 5 de diciembre de 2026", text)
        self.assertRegex(html, r'alt="Logo" src="data:image/png;base64,')
        self.assertNotIn('class="page mk-facebook"', html)
        # Un reporte guardado antes, solo con la suma, se sigue imprimiendo.
        old = json.loads(report.report_json)
        old["instagram_data"]["summary_by_type"] = {
            "REEL": {"posts": 7, "views": 1, "reach": 98765, "total_interactions": 1, "video_views": 1}}
        report.active = False
        copy = report.copy({"report_json": json.dumps(old), "partner_id": self.partner.copy().id})
        html = self.env["ir.actions.report"]._render_qweb_html(action["report_name"], copy.ids)[0].decode()
        self.assertIn("98765", html)
        self.assertNotIn("Alcance promedio por post", html)
        # El PDF es la copia guardada: no cambia si después cambian los datos.
        self.env["gl.social.daily"].search([("partner_id", "=", self.partner.id)]).unlink()
        self.assertEqual(report._saved_report()["facebook_data"]["totals"]["page_media_view"], 200)
        # El período pasa a Inteligencia, que consulta a la IA.
        context = report.action_open_research()["context"]
        self.assertEqual((context["default_partner_id"], context["default_date_end"]),
                         (self.partner.id, report.date_end))

    def test_instagram_reach_ranges_are_not_added(self):
        self.partner.sudo().write({"instagram_page_id": "2", "facebook_page_access_token": "P"})
        Daily, module = self.env["gl.social.daily"], "odoo.addons.gl_geniolibre.models.gl_social_metrics"
        answers = [{"reach": 500, "accounts_engaged": 20, "follows_and_unfollows": 3},
                   {"reach": 700, "follows_and_unfollows": 4}, {"reach": 40, "follows_and_unfollows": 1}]

        def fetch(days):
            pending = iter(answers)
            with patch(f"{module}._meta_get", lambda *a, **kw: {"followers_count": 9, "media_count": 8}), \
                 patch(f"{module}._meta_insights", lambda *a, **kw: [
                     {"name": name, "total_value": {"value": value}} for name, value in next(pending).items()]):
                return Daily._fetch_range_extras(self.partner, "instagram", self._day(days - 1), self._day(0))

        short = fetch(30)
        self.assertEqual((short["reach"], short["accounts_engaged"]), (500, 20))
        self.assertNotIn("tramos", short)

        extra = fetch(61)
        self.assertNotIn("reach", extra)
        self.assertEqual([t["reach"] for t in extra["tramos"]], [500, 700, 40])
        self.assertEqual([t["accounts_engaged"] for t in extra["tramos"]], [20, None, None], "Sin dato no es cero")
        self.assertEqual((extra["tramos"][0]["desde"], extra["tramos"][-1]["desde"], extra["tramos"][-1]["hasta"]),
                         (str(self._day(60)), str(self._day(0)), str(self._day(0))))
        self.assertEqual(extra["follows_and_unfollows"], 8)

        self._all_networks()
        self.startPatcher(patch.object(type(Daily), "_fetch_range_extras", lambda _s, p, network, *a: (
            extra if network == "instagram" else {})))
        report = self._report()
        report.action_generate()
        self.assertIsNone(json.loads(report.report_json)["instagram_data"]["totals"]["reach"])
        self.assertIn("por tramos, sin sumar", report.notes)
        self.assertIn("personas únicas por tramo", report.summary_html)
        html = self.env["ir.actions.report"]._render_qweb_html(
            "gl_geniolibre.gl_social_report_template", report.ids)[0].decode()
        self.assertIn("Personas únicas por tramo", html)
        self.assertNotIn("1240", html)

    def test_report_text(self):
        html = report_text("⚽🔥 ¿𝗤𝘂𝗶𝗲𝗿𝗲𝘀 ❤️ <b>más</b>? 🇵🇪 S/.48 #1 ™")
        self.assertIsInstance(html, Markup)
        self.assertEqual(html.count('src="data:image/png;base64,'), 5)
        self.assertEqual(" ".join(re.sub(r"<img[^>]*>", "", html).split()),
                         "¿Quieres &lt;b&gt;más&lt;/b&gt;? S/.48 #1")
        self.assertEqual(report_text("uno dos tres", 9), "uno dos…")
        self.assertEqual(report_text("uno dos", 9), "uno dos")
        self.assertEqual(report_text("𝗖" * 3 + " i\u0301" * 3, 9), "CCC í í…", "Cortado antes de unir acentos")
        self.assertEqual(report_text(None), "")

    def test_monthly_pdf_compares_both_months(self):
        self.partner.sudo().write({
            "facebook_page_id": "1", "instagram_page_id": "2", "facebook_page_access_token": "P",
            "facebook_ad_account": False})
        start = date(2026, 11, 1)
        self.env["gl.social.daily"].create([{
            "partner_id": self.partner.id, "network": network, "date": start + timedelta(days=i),
            "views": 20 if i >= 30 else 10, "reach": 40 if i >= 30 else 50, "interactions": 1, "followers": 100 + i,
            "fetched_at": "2027-01-10",
            "unavailable": "followers" if network == "instagram" and i < 30 else False,
        } for network in ("facebook", "instagram") for i in range(61)])
        with freeze_time("2027-01-10 15:00:00"):
            report = self.env["gl.social.reports"].create({"partner_id": self.partner.id})
        self.assertEqual((report.month, report.compare_month), ("2026-12", "2026-11"))
        deltas = json.loads(report.report_json)["deltas"]
        self.assertEqual(deltas["facebook_data.totals.page_media_view"],
                         {"before": 300, "text": "▲ 106.7 %", "trend": "up"})
        self.assertIn("facebook_data.totals.page_follows", deltas)
        self.assertNotIn("instagram_data.account_metrics.followers_count", deltas, "Noviembre no tiene seguidores")
        html = self.env["ir.actions.report"]._render_qweb_html(
            "gl_geniolibre.gl_social_report_template", report.ids)[0].decode()
        text = " ".join(re.sub(r"<[^>]+>", " ", html).split())
        self.assertIn("Comparado con noviembre 2026", text)
        self.assertIn("620 Vistas de contenido antes 300 ▲ 106.7 %", text)
        self.assertIn("40 Alcance diario promedio antes 50 ▼ 20.0 %", text)
        self.assertNotIn("Preliminar", text)
        self.assertNotIn("Por tramos", text)

    def test_past_period_explains_missing_followers(self):
        self._all_networks()
        self.startPatcher(patch.object(type(self.env["gl.social.daily"]), "_fetch_range_extras", lambda *a: (
            {"followers_count": 1234} if a[2] == "instagram" else {})))
        report = self._report()
        report.action_generate()
        self.assertNotIn("sin seguidores", report.notes)
        self.assertEqual(json.loads(report.data_json)["facebook"]["totals"]["posts_likes"], 35)
        self.env["gl.social.daily"].search([("network", "=", "instagram")]).unavailable = "followers"
        report.action_generate()
        self.assertIn("Instagram: sin seguidores al ", report.notes)
        self.assertNotIn("1234", report.report_json, "Los de hoy no van en un reporte de otra fecha")
        self.assertIsNone(json.loads(report.report_json)["instagram_data"]["account_metrics"]["followers_count"])

    def test_only_chosen_networks(self):
        self._all_networks()
        names = self.env["red.social_reporte"].search([("name", "in", ("Facebook", "GoogleAds"))])
        report = self._report(red_ids=[(6, 0, names.ids)])
        report.action_generate()
        data = json.loads(report.report_json)
        self.assertEqual({k for k, v in data.items() if k.endswith("_data") and v}, {"facebook_data"})
        self.assertEqual(set(json.loads(report.data_json)), {"facebook"})
        self.assertIn("Google Ads: el cliente no la tiene conectada", report.notes)
        self.assertFalse(self.calls)

    def test_print_needs_generate_and_permissions(self):
        report = self._report()
        with self.assertRaises(ValidationError):
            report.action_print_report()
        report.action_generate()
        user = new_test_user(self.env, login="gl_report_reader", groups="base.group_user")
        portal = new_test_user(self.env, login="gl_report_portal", groups="base.group_portal")
        Report = self.env["report.gl_geniolibre.gl_social_report_template"]
        self.assertTrue(Report.with_user(user)._get_report_values(report.ids)["report_data"][report.id])
        with self.assertRaises(AccessError):
            Report.with_user(portal)._get_report_values(report.ids)
        self.assertFalse(self.Ads.with_user(user).has_access("unlink"))
