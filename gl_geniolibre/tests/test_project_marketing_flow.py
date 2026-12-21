# -*- coding: utf-8 -*-
"""Publicaciones Paga contra una Graph API falsa: importar, métricas,
paginación, errores de red y sincronización desde la tarea."""
import json
from urllib.parse import parse_qsl, urlparse, urlsplit

import requests

INSIGHTS = {"data": [{"spend": "12.50", "reach": "1000", "impressions": "2500", "frequency": "2.5",
                      "clicks": "40", "ctr": "1.6", "cpc": "0.31", "cpm": "5.0",
                      "actions": [{"action_type": "onsite_conversion.messaging_conversation_started_7d", "value": "7"},
                                  {"action_type": "link_click", "value": "40"}],
                      "cost_per_action_type": [{"action_type": "onsite_conversion.messaging_conversation_started_7d", "value": "1.78"}]}]}
CREATIVE = {"id": "cr1", "effective_object_story_id": "123_456", "image_url": "https://scontent.example/img.jpg",
            "object_story_spec": {"page_id": "123", "link_data": {"message": "Escríbenos", "link": "https://wa.me/51999888777",
                                                                  "call_to_action": {"type": "WHATSAPP_MESSAGE"}}}}
CAMPAIGN = {"id": "c1", "name": "Campaña Verano", "status": "ACTIVE", "configured_status": "ACTIVE",
            "effective_status": "ACTIVE", "buying_type": "AUCTION", "objective": "OUTCOME_SALES",
            "special_ad_categories": [], "daily_budget": "2000", "start_time": "2026-01-01T10:00:00-0500",
            "insights": INSIGHTS}
ADSET = {"id": "s1", "name": "Conjunto Lima", "status": "ACTIVE", "configured_status": "ACTIVE", "effective_status": "ACTIVE",
         "campaign_id": "c1", "daily_budget": "1500", "start_time": "2026-01-01T10:00:00-0500",
         "optimization_goal": "CONVERSATIONS", "billing_event": "IMPRESSIONS", "destination_type": "WHATSAPP",
         "targeting": {"age_min": 18, "age_max": 45, "geo_locations": {"countries": ["PE"], "cities": [{"key": "1", "name": "Lima"}]},
                       "flexible_spec": [{"interests": [{"id": "6003", "name": "Moda"}]}]},
         "insights": INSIGHTS}
AD = {"id": "a1", "name": "Anuncio 1", "status": "ACTIVE", "configured_status": "ACTIVE", "effective_status": "ACTIVE",
      "creative": CREATIVE, "preview_shareable_link": "https://fb.me/preview", "campaign": {"id": "c1"}, "insights": INSIGHTS}


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.text = json.dumps(payload)
        self.headers = {"Content-Type": "application/json"}
        self.ok = status < 400

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code} Error", response=self)




class FakeMeta:
    def __init__(self):
        self.calls = []
        self.fail = None          # "network" | "http" | "html" | None
        self.tokens = set()
        self.daily = {}
        self.insight_calls = []
        self.many_campaigns = 0   # >0: paginar campañas

    def handle(self, method, url, params=None, data=None, **kw):
        params = dict(params or {})
        parts = urlsplit(url)
        params.update(parse_qsl(parts.query))
        url = parts._replace(query="").geturl()
        self.calls.append((method, url, params.get("after"), (params or {}).get("access_token") or (data or {}).get("access_token")))
        self.tokens.add((params or {}).get("access_token") or (data or {}).get("access_token"))
        if self.fail == "network":
            raise requests.exceptions.ConnectionError("red cortada (prueba)")
        if self.fail == "http":
            return FakeResponse({"error": {"message": "Invalid OAuth access token.", "type": "OAuthException", "code": 190}}, 400)
        if self.fail == "html":
            resp = FakeResponse({}, 502)
            resp.json = lambda: (_ for _ in ()).throw(ValueError("Expecting value"))
            return resp
        path = urlparse(url).path.split("/", 2)[-1]
        if path == "me/adaccounts":
            return FakeResponse({"data": [{"name": "Cuenta Cliente", "account_id": "111", "id": "act_111"}]})
        if path == "act_111/campaigns":
            if self.many_campaigns:
                page = int(params.get("after") or 0)
                size = 2
                items = [dict(CAMPAIGN, id=f"c{i}", name=f"Campaña {i}") for i in range(1, self.many_campaigns + 1)]
                chunk = items[page:page + size]
                body = {"data": chunk}
                if page + size < len(items):
                    body["paging"] = {"cursors": {"after": str(page + size)}, "next": f"https://graph.facebook.com/v20.0/act_111/campaigns?after={page + size}"}
                return FakeResponse(body)
            return FakeResponse({"data": [CAMPAIGN]})
        if path == "act_111/insights":
            import datetime as _dt
            rng = json.loads(params["time_range"])
            since = _dt.date.fromisoformat(rng["since"])
            until = _dt.date.fromisoformat(rng["until"])
            rows = []
            for day, spend in self.daily.items():
                if since <= day <= until:
                    row = {"date_start": str(day), "date_stop": str(day), "spend": str(spend),
                           "impressions": "1000", "reach": "800", "clicks": "10",
                           "actions": [{"action_type": "onsite_conversion.messaging_conversation_started_7d", "value": "2"}]}
                    if params.get("level") == "ad":
                        row["ad_id"] = "a1"
                    if params.get("level") == "campaign":
                        row.update(campaign_id="c1", campaign_name="Campaña Verano")
                    rows.append(row)
            self.insight_calls.append((params.get("level"), rng["since"], rng["until"]))
            return FakeResponse({"data": rows})
        if path == "c1/adsets":
            return FakeResponse({"data": [ADSET]})
        if path == "s1/ads":
            return FakeResponse({"data": [AD]})
        if path in ("c1",):
            return FakeResponse({"id": "c1", "insights": INSIGHTS})
        if path == "a1":
            return FakeResponse(dict(AD, campaign=CAMPAIGN, adset=ADSET))
        if path == "cr1":
            return FakeResponse(CREATIVE)
        return FakeResponse({"error": {"message": f"Unknown path {path}", "code": 100}}, 400)

    def get(self, url, params=None, **kw):
        return self.handle("GET", url, params=params, **kw)

    def post(self, url, data=None, **kw):
        return self.handle("POST", url, data=data, **kw)

    def request(self, method, url, params=None, data=None, **kw):
        return self.handle(method, url, params=params, data=data, **kw)


from unittest.mock import MagicMock, patch

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user


@tagged("post_install", "-at_install")
class TestProjectMarketingFlow(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        icp = cls.env["ir.config_parameter"].sudo()
        icp.set_str("gl_facebook.api_version", "v20.0")
        icp.set_str("gl_facebook.meta_system_user_access_token", "SYS-TOKEN")
        icp.set_str("gl_facebook.meta_system_user_token_expires_at", "")
        cls.user = new_test_user(
            cls.env, login="gl_paid_user",
            groups="base.group_user,project.group_project_user,gl_geniolibre.group_project_task_user",
        )
        cls.partner = cls.env["res.partner"].create({"name": "Cliente Pago"})

    def setUp(self):
        super().setUp()
        self.meta = FakeMeta()
        self.startPatcher(patch(
            "requests.sessions.Session.request",
            lambda session, method, url, **kw: self.meta.request(method, url, **kw),
        ))
        self.startPatcher(patch("requests.get", self.meta.get))
        self.startPatcher(patch("requests.post", self.meta.post))
        self.uenv = self.env(user=self.user)
        # Fuera del cron real no se puede hacer commit.
        self.startPatcher(patch.object(type(self.env["ir.cron"]), "_commit_progress", MagicMock(return_value=60.0)))

    def _import(self):
        wizard = self.uenv["project.marketing.import.wizard"].create({"name": "Import", "partner_id": self.partner.id})
        wizard.action_sync_accounts()
        wizard.ad_account_id = self.uenv["facebook.ad.account"].search([("account_id", "=", "111")])
        wizard.action_load_campaigns()
        wizard.campaign_id = self.uenv["marketing.meta.campaign"].search([("external_id", "=", "c1")])
        wizard.action_load_adsets()
        wizard.adset_id = self.uenv["marketing.meta.adset"].search([("external_id", "=", "s1")])
        wizard.action_load_ads()
        wizard.meta_ad_id = self.uenv["marketing.meta.ad"].search([("external_id", "=", "a1")])
        action = wizard.action_import_chain()
        return self.uenv["project.marketing"].browse(action["res_id"])

    def test_task_user_imports_and_reviews(self):
        marketing = self._import()
        self.assertTrue(marketing.ad_account_id.last_sync_at)
        self.assertEqual(marketing.meta_ad_id.whatsapp_number, "51999888777")
        marketing.action_revisar()
        marketing.action_sync_campaign_metrics()
        marketing.action_sync_ad_metrics()
        self.assertEqual(marketing.ad_spend, 12.5)
        self.assertFalse(any(method == "POST" for method, _url, _after, _token in self.meta.calls),
                         "Publicaciones Paga no debe escribir en Meta")

    def test_campaigns_follow_pages(self):
        self._import()
        self.meta.many_campaigns = 5
        self.uenv["facebook.ad.account"].search([("account_id", "=", "111")]).action_sync_campaigns()
        count = self.env["marketing.meta.campaign"].search_count([("external_id", "in", ["c1", "c2", "c3", "c4", "c5"])])
        self.assertEqual(count, 5)

    def test_meta_errors_are_readable(self):
        account = self._import().ad_account_id
        for mode, text in (("network", "No se pudo conectar con Meta"),
                           ("http", "Invalid OAuth access token. (código 190)"),
                           ("html", "respuesta no válida (HTTP 502)")):
            self.meta.fail = mode
            with self.subTest(mode=mode), self.assertRaisesRegex(ValidationError, text.replace("(", r"\(").replace(")", r"\)")):
                account.action_sync_campaigns()

    def test_task_edit_keeps_marketing_state(self):
        project = self.env["project.project"].create({"name": "Proyecto Pago", "partner_id": self.partner.id})
        task = self.uenv["project.task"].create({
            "name": "Post pagado", "project_id": project.id, "partner_id": self.partner.id,
            "fecha_publicacion": fields.Datetime.now(), "presupuesto": 50,
        })
        task.sudo().write({"post_estado": "Publicado"})
        task.write({"activar_publicidad_paga": True, "inicio_promocion": fields.Date.today()})
        marketing = task.marketing_record_id
        self.assertEqual(marketing.marketing_state, "por_publicitar")
        marketing.sudo().write({"marketing_state": "publicado", "name": "Nombre del equipo"})
        task.write({"name": "Post pagado v2", "presupuesto": 80})
        self.assertEqual(marketing.marketing_state, "publicado")
        self.assertEqual(marketing.name, "Nombre del equipo")
        self.assertEqual(marketing.budget, 80)

    def test_nightly_cron_refreshes_and_isolates_errors(self):
        marketing = self._import()
        marketing.sudo().write({"ad_spend": 0.0})
        self.env["project.marketing"]._cron_refresh_paid_publications()
        self.assertEqual(marketing.ad_spend, 12.5)
        self.assertFalse(marketing.error_message)

        state = marketing.marketing_state
        self.meta.fail = "http"
        self.env["project.marketing"]._cron_refresh_paid_publications()
        self.assertEqual(marketing.marketing_state, state, "Un error de Meta no debe cambiar el estado")
        self.assertIn("código 190", marketing.error_message)

    def test_nightly_cron_runs_at_11pm(self):
        cron = self.env.ref("gl_geniolibre.ir_cron_refresh_paid_publications")
        self.assertEqual((cron.interval_number, cron.interval_type), (1, "days"))
        self.env.ref("base.user_admin").tz = "America/Lima"
        nextcall = self.env["project.marketing"]._paid_refresh_next_call()
        self.assertEqual(nextcall.hour, 4)  # 23:00 en Lima = 04:00 UTC
        self.assertEqual((nextcall.minute, nextcall.second), (0, 0))

    def test_only_system_user_token_is_used(self):
        self.env["ir.config_parameter"].sudo().set_str("gl_facebook.api_key", "PERSONAL-TOKEN")
        marketing = self._import()
        marketing.action_revisar()
        project = self.env["project.project"].create({"name": "Proyecto Ads", "partner_id": self.partner.id})
        self.partner.sudo().id_facebook_ad_account = "111"
        project.fetch_facebook_campaigns()
        self.assertTrue(project.facebook_ad_campaigns_ids)
        self.assertEqual(self.meta.tokens, {"SYS-TOKEN"})

    def test_dashboard_summary(self):
        marketing = self._import()
        marketing.action_sync_ad_metrics()
        marketing.sudo().write({"budget": 10.0, "error_message": "falló"})
        data = self.uenv["project.marketing"].get_paid_dashboard_data(partner_id=self.partner.id)
        self.assertEqual(data["kpis"]["total"], 1)
        self.assertEqual(data["kpis"]["lifetime_spend"], 12.5)
        self.assertEqual(data["kpis"]["spend"], 0.0)  # sin métricas diarias en el período
        self.assertTrue(data["can_refresh"])
        alerts = {a["key"]: a for a in data["alerts"]}
        self.assertIn(marketing.id, alerts["error"]["ids"])
        self.assertIn(marketing.id, alerts["over_budget"]["ids"])
        self.assertEqual([s["key"] for s in data["states"]], ["por_publicitar", "publicado", "pausado", "terminado"])
        # Filtro por cliente
        other = self.env["res.partner"].create({"name": "Otro cliente"})
        filtered = self.uenv["project.marketing"].get_paid_dashboard_data(partner_id=other.id)
        self.assertEqual(filtered["kpis"]["total"], 0)
        # Un usuario interno solo lee: ve el resumen pero no puede actualizar
        reader = new_test_user(self.env, login="gl_paid_reader", groups="base.group_user")
        self.assertFalse(self.env(user=reader)["project.marketing"].get_paid_dashboard_data()["can_refresh"])
        with self.assertRaises(ValidationError):
            self.env(user=reader)["project.marketing"].action_refresh_paid_dashboard()

    def test_dashboard_refresh_now(self):
        marketing = self._import()
        marketing.sudo().meta_ad_id.spend = 0.0
        result = self.uenv["project.marketing"].action_refresh_paid_dashboard()
        self.assertGreaterEqual(result["done"], 1)
        self.assertEqual(marketing.ad_spend, 12.5)
        self.assertFalse(marketing.error_message)

    def test_only_system_user_accounts_remain(self):
        Account = self.env["facebook.ad.account"]
        loose = Account.create({"name": "Personal suelta", "account_id": "888"})
        used = Account.create({"name": "Personal con datos", "account_id": "999"})
        self.env["project.marketing"].create({"name": "Vieja", "partner_id": self.partner.id, "ad_account_id": used.id})
        self.uenv["project.marketing"]._refresh_paid_publications()
        self.assertFalse(loose.exists(), "Cuenta sin datos que el sistema no ve: se borra")
        self.assertFalse(used.active, "Cuenta con datos que el sistema no ve: se archiva")
        visible = self.uenv["facebook.ad.account"].search([]).mapped("account_id")
        self.assertIn("111", visible)
        self.assertNotIn("999", visible)

    def test_partner_facebook_button_uses_system_token_for_accounts(self):
        self.env["ir.config_parameter"].sudo().set_str("gl_facebook.api_key", "PERSONAL-TOKEN")
        self.partner.sudo().facebook_page_id = "123"
        try:
            self.partner.facebook_obtener_datos()
        except ValidationError:
            pass  # la página falsa no existe; importa qué token se usó para las cuentas
        account_calls = [c for c in self.meta.calls if c[1].endswith("/me/adaccounts")]
        self.assertTrue(account_calls)
        self.assertEqual({c[3] for c in account_calls}, {"SYS-TOKEN"})
        self.assertTrue(self.env["facebook.ad.account"].search([("account_id", "=", "111")]))

    def test_account_removed_in_meta_disappears_and_returns(self):
        self._import()
        account = self.env["facebook.ad.account"].search([("account_id", "=", "111")])
        Accounts = self.uenv["facebook.ad.account"]
        # Meta deja de mostrar la cuenta al usuario del sistema
        original = self.meta.handle

        def no_accounts(method, url, params=None, data=None, **kw):
            if url.endswith("/me/adaccounts"):
                return FakeResponse({"data": []})
            return original(method, url, params=params, data=data, **kw)

        self.meta.handle = no_accounts
        Accounts._sync_from_meta()
        self.assertFalse(account.active)
        self.assertNotIn("111", Accounts.search([]).mapped("account_id"))
        # Se la vuelven a dar: aparece otra vez
        self.meta.handle = original
        Accounts._sync_from_meta()
        self.assertTrue(account.active)
        self.assertIn("111", Accounts.search([]).mapped("account_id"))

    def test_dashboard_date_range(self):
        import datetime as dt
        marketing = self._import()
        today = fields.Date.context_today(marketing)
        first = today.replace(day=1)
        last_month_day = first - dt.timedelta(days=5)
        self.meta.daily = {today: 4.0, last_month_day: 7.0}
        self.uenv["project.marketing"].action_refresh_paid_dashboard()
        # Primera vez: trae un año en tramos
        self.assertTrue(any(lvl == "ad" for lvl, _s, _u in self.meta.insight_calls))
        self.assertLessEqual(min(s for _l, s, _u in self.meta.insight_calls), str(today - dt.timedelta(days=365)))

        Mk = self.uenv["project.marketing"]
        month = Mk.get_paid_dashboard_data(partner_id=self.partner.id)
        self.assertEqual(month["date_from"], str(first))
        self.assertEqual(month["kpis"]["spend"], 4.0)
        self.assertEqual(month["kpis"]["results"], 2.0)
        self.assertTrue(month["has_daily"])
        wide = Mk.get_paid_dashboard_data(partner_id=self.partner.id, date_from=str(last_month_day), date_to=str(today))
        self.assertEqual(wide["kpis"]["spend"], 11.0)
        self.assertEqual(wide["kpis"]["impressions"], 2000)
        account_row = next(a for a in wide["accounts"] if a["name"] == "Cuenta Cliente")
        self.assertEqual(account_row["spend"], 11.0)
        self.assertEqual(wide["kpis"]["publications_spend"], 11.0)
        campaign = next(c for c in wide["campaigns"] if c["external_id"] == "c1")
        self.assertEqual((campaign["name"], campaign["spend"]), ("Campaña Verano", 11.0))
        self.assertTrue(campaign["id"])
        active = next(st for st in wide["campaign_states"] if st["key"] == "publicado")
        self.assertIn(campaign["id"], active["ids"])
        self.assertGreaterEqual(active["spend"], 11.0)
        # Segunda vez: solo los últimos días
        self.meta.insight_calls = []
        self.meta.daily = {today: 5.0, last_month_day: 7.0}
        self.uenv["project.marketing"].action_refresh_paid_dashboard()
        self.assertTrue(all(s >= str(today - dt.timedelta(days=5)) for _l, s, _u in self.meta.insight_calls))
        self.assertEqual(Mk.get_paid_dashboard_data(partner_id=self.partner.id)["kpis"]["spend"], 5.0)

    def test_dashboard_shows_last_spend_and_meta_errors(self):
        import datetime as dt
        self._import()
        today = fields.Date.context_today(self.env["project.marketing"])
        old_day = today.replace(day=1) - dt.timedelta(days=40)
        self.meta.daily = {old_day: 9.0}
        self.uenv["project.marketing"].action_refresh_paid_dashboard()
        data = self.uenv["project.marketing"].get_paid_dashboard_data(partner_id=self.partner.id)
        self.assertEqual(data["kpis"]["spend"], 0.0)
        self.assertEqual(data["last_spend_date"], str(old_day))
        self.assertFalse([e for e in data["refresh_errors"] if e.startswith("Cuenta Cliente")])
        self.assertTrue(data["last_sync"])
        # Meta rechaza las métricas por día: el error se ve en el botón y en el dashboard
        original = self.meta.handle

        def failing(method, url, params=None, data=None, **kw):
            if url.endswith("/insights"):
                return FakeResponse({"error": {"message": "Unsupported request", "code": 100}}, 400)
            return original(method, url, params=params, data=data, **kw)

        self.meta.handle = failing
        result = self.uenv["project.marketing"].action_refresh_paid_dashboard()
        self.assertTrue(any("Unsupported request" in e for e in result["daily_errors"]))
        data = self.uenv["project.marketing"].get_paid_dashboard_data(partner_id=self.partner.id)
        self.assertTrue(any("Unsupported request" in e for e in data["refresh_errors"]))
        # Lo ya guardado se mantiene
        self.assertEqual(data["last_spend_date"], str(old_day))

    def test_dashboard_counts_account_spend_without_publications(self):
        """El gasto de las cuentas se ve aunque no haya publicaciones importadas."""
        self.env["ir.config_parameter"].sudo().set_str("gl_facebook.api_key", "")
        self.uenv["project.marketing.import.wizard"].create({"name": "x", "partner_id": self.partner.id}).action_sync_accounts()
        account = self.env["facebook.ad.account"].search([("account_id", "=", "111")])
        self.partner.sudo().facebook_ad_account = account
        today = fields.Date.context_today(self.env["project.marketing"])
        self.meta.daily = {today: 6.0}
        self.uenv["project.marketing"].action_refresh_paid_dashboard()
        data = self.uenv["project.marketing"].get_paid_dashboard_data(account_id=account.id)
        self.assertEqual(data["kpis"]["spend"], 6.0)
        self.assertEqual(data["kpis"]["publications_spend"], 0.0)
        self.assertEqual(data["clients"][0]["name"], "Cliente Pago")
