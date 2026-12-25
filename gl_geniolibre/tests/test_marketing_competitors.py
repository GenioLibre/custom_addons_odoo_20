# -*- coding: utf-8 -*-
"""Competidores de Instagram sin llamadas reales."""
from datetime import timedelta
from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user

from odoo.addons.gl_geniolibre.models.gl_marketing_competitors import parse_instagram_accounts

REQUEST = "odoo.addons.gl_geniolibre.models.gl_marketing_competitors._meta_request"


@tagged("post_install", "-at_install")
class TestMarketingCompetitors(TransactionCase):

    def setUp(self):
        super().setUp()
        self.env.user.tz = "America/Lima"
        self.env["ir.config_parameter"].sudo().set_str("gl_facebook.api_version", "v25.0")
        self.last = self.env["gl.social.daily"]._last_closed_day()
        self.partner = self.env["res.partner"].create({
            "name": "Florería", "instagram_page_id": "77", "facebook_page_access_token": "PAGE-TOKEN"})
        self.research = self.env["gl.marketing.intelligence"].create({
            "name": "Rivales", "partner_id": self.partner.id, "discovery_sources": "owned",
            "competitor_accounts": "@Rosas.Lima\nhttps://www.instagram.com/tulipan_pe/?hl=es"})
        self.calls = []
        self.errors = {}
        self.old_api = False
        self.startPatcher(patch(REQUEST, self._request))

    def _post(self, ago, **vals):
        # 01:00 UTC es la noche anterior en Lima.
        return {"timestamp": f"{self.last - timedelta(days=ago)}T01:00:00+0000", "media_type": "IMAGE",
                "comments_count": 2, "like_count": 10, "caption": "Flores", "permalink": f"https://ig/p{ago}", **vals}

    def _request(self, method, url, *, params=None, **_kw):
        self.calls.append((url, params))
        account = params["fields"].split("username(")[1].split(")")[0]
        if self.old_api and "view_count" in params["fields"]:
            return 400, {"error": {"code": 100, "message": "nonexisting field (view_count)"}}
        if account in self.errors:
            return 400, {"error": {"code": self.errors[account], "message": "Error de Meta"}}
        return 200, {"business_discovery": {
            "username": account, "name": "Rosas", "biography": "Envíos\nen Lima", "followers_count": 1000,
            "media_count": 400, "media": {"data": [
                self._post(1, media_type="VIDEO", media_product_type="REELS", like_count=98, view_count=5000,
                           caption="Reel ganador"),
                self._post(2), {k: v for k, v in self._post(3).items() if k != "like_count"},
                self._post(200, like_count=99999)]}}}

    def test_accounts_can_be_names_or_links(self):
        self.assertEqual(parse_instagram_accounts("@Uno, uno instagram.com/dos/reels\n www.instagram.com/tres"),
                         (["uno", "dos", "tres"], []))
        for bad in ("uno){id}", "ñandú", " ".join(f"c{i}" for i in range(11))):
            with self.assertRaises(ValidationError):
                self.research.competitor_accounts = bad

    def test_competitors_become_evidence(self):
        summary = self.research._run_collection()
        self.assertIn("2 nuevos", summary)
        self.assertEqual(self.calls[0][0], "https://graph.facebook.com/v25.0/77")
        refs = self.research.reference_ids
        self.assertEqual(set(refs.mapped("name")), {"@rosas.lima", "@tulipan_pe"})
        ref = refs.filtered(lambda r: r.name == "@rosas.lima")
        self.assertEqual((ref.kind, ref.url, ref.engagement_count, ref.views_count),
                         ("competitor", "https://www.instagram.com/rosas.lima/", 112, 0))
        for text in ("Seguidores: 1000", "3 publicaciones vistas", "1 publicaciones ocultan los me gusta",
                     "54 me gusta y 2 comentarios, 5.60% de sus seguidores", "reel 100 en 1", "20:00", "5000 vistas",
                     "Reel ganador https://ig/p1"):
            self.assertIn(text, ref.notes)
        self.assertNotIn("99999", ref.notes, "Fuera del período")
        self.assertNotIn("PAGE-TOKEN", ref.notes)
        self.assertIn("Reel ganador", self.research._build_prompt())
        self.research.action_compare_references()
        self.assertIn("@tulipan_pe", self.research.comparison_report)

    def test_repeat_updates_and_removed_competitor_leaves(self):
        self.research._run_collection()
        self.research.report = "Informe"
        self.assertIn("0 nuevos, 2 actualizados", self.research._run_collection())
        self.assertTrue(self.research.report, "Sin cambios no se pierde el análisis")
        user = new_test_user(self.env, login="gl_rival_user",
                             groups="base.group_user,gl_geniolibre.group_project_task_user")
        self.research.with_user(user).competitor_accounts = "tulipan_pe"
        self.research.with_user(user)._run_collection()
        self.assertEqual(self.research.reference_ids.mapped("name"), ["@tulipan_pe"])
        self.assertFalse(self.research.report)

    def test_errors(self):
        self.errors = {"rosas.lima": 110}
        summary = self.research._run_collection()
        self.assertIn("@rosas.lima: Instagram no la muestra", summary)
        self.assertEqual(self.research.reference_ids.mapped("name"), ["@tulipan_pe"])
        # Un problema del token no se repite con cada competidor.
        self.errors = {"rosas.lima": 190}
        self.calls.clear()
        self.assertIn("Error de Meta", self.research._run_collection())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.research.reference_ids), 1, "Un fallo no borra lo guardado")
        self.partner.instagram_page_id = False
        self.assertIn("necesita su Instagram conectado", self.research._run_collection())

    def test_old_api_without_views(self):
        self.old_api = True
        self.assertIn("2 nuevos", self.research._run_collection())

    def test_next_research_proposes_the_same_competitors(self):
        new = self.env["gl.marketing.intelligence"].create({"name": "Enero", "partner_id": self.partner.id})
        self.assertEqual(new.competitor_accounts, self.research.competitor_accounts)
        other = self.env["res.partner"].create({"name": "Otro"})
        self.assertFalse(self.env["gl.marketing.intelligence"].create(
            {"name": "Otra", "partner_id": other.id}).competitor_accounts)
