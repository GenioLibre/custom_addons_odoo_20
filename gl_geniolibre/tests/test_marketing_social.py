# -*- coding: utf-8 -*-
"""Pruebas de prioridad de redes sin realizar llamadas externas."""
import json

from unittest.mock import patch

from lxml import etree

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.safe_eval import safe_eval


@tagged("post_install", "-at_install")
class TestGlMarketingSocial(TransactionCase):

    def setUp(self):
        super().setUp()
        self.partner = self.env["res.partner"].create({"name": "Cliente de prueba GL"})
        self.other_partner = self.env["res.partner"].create({"name": "Otro cliente GL"})
        self.research = self.env["gl.marketing.intelligence"].create({
            "name": "Investigación social", "partner_id": self.partner.id,
            "industry": "Educación vial",
        })

    def test_imports_only_owned_reports_and_selected_networks(self):
        Reports = self.env["gl.social.reports"]
        Reports.create({
            "partner_id": self.partner.id,
            "date_start": fields.Date.today(), "date_end": fields.Date.today(),
            "report_generated": True,
            "data_json": json.dumps({
                "redes": {
                    "facebook": {"reach": 1300, "impressions": 2100},
                    "instagram": {"followers": 250, "views": 400},
                    "tiktok": {"views": 1500},
                    "linkedin": {"clicks": 25},
                },
                "customer_phone": "555-1234",
            }),
        })
        Reports.create({
            "partner_id": self.other_partner.id,
            "data_json": json.dumps({"facebook": {"reach": 999999}}),
        })
        self.research.write({
            "discovery_sources": "owned", "social_facebook": True,
            "social_instagram": True, "social_tiktok": False, "social_linkedin": False,
        })
        first = self.research._run_collection()
        self.assertIn("2 referencias nuevas", first)
        refs = self.research.reference_ids
        self.assertEqual(set(refs.mapped("platform")), {"facebook", "instagram"})
        self.assertNotIn("999999", "\n".join(refs.mapped("notes")))
        self.assertNotIn("555-1234", "\n".join(refs.mapped("notes")))
        second = self.research._run_collection()
        self.assertIn("2 actualizadas", second)
        self.assertEqual(len(self.research.reference_ids), 2)

    def test_prompt_and_social_scope_approval(self):
        reference = self.env["gl.marketing.reference"].create({
            "research_id": self.research.id,
            "name": "Reel Instagram",
            "kind": "competitor",
            "platform": "instagram",
            "url": "https://www.instagram.com/",
            "notes": "Portada con pregunta, observada por el equipo.",
        })
        self.assertIn("facebook, instagram, tiktok, linkedin", self.research._build_prompt())
        self.research.response_json = json.dumps({
            "resumen": "Una sola referencia; evidencia insuficiente para generalizar.",
            "hallazgos": [{"texto": "Referencia con pregunta en portada.", "fuentes": [reference.id]}],
            "oportunidades": [], "recomendaciones": [],
        })
        self.research.action_apply_report()
        self.research.action_approve()
        self.research.get_strategy_context(self.partner)
        self.research.social_tiktok = False
        with self.assertRaises(ValidationError):
            self.research.get_strategy_context(self.partner)

    def test_copy_prompts_is_a_setting(self):
        manual = {
            "view_gl_marketing_intelligence_form": (
                "prompt", "response_json", "video_prompt", "video_response_json", "action_prepare_prompt",
                "action_apply_report", "action_prepare_video_prompt", "action_apply_video_analysis"),
            "view_gl_contenido_flujo_form": (
                "promtp_ideas", "promtp_respuesta", "promtp_refinamiento", "promtp_respuesta_refinamiento",
                "action_preparar_prompt", "crear_ideas", "generate_prompt_reunion", "aceptar_refinamiento",
                "prompt_festivos", "prompt_instrucciones"),
        }
        for xmlid, names in manual.items():
            arch = etree.fromstring(self.env.ref(f"gl_geniolibre.{xmlid}").arch_db)
            for name in names:
                nodes = arch.xpath(f"//*[@name='{name}']")
                self.assertTrue(nodes, name)
                for node in nodes:
                    self.assertTrue(node.xpath("ancestor-or-self::*[contains(@invisible, 'not copiar_prompts')]"), name)
        # Nunca las dos formas a la vez: al copiar y pegar se ocultan los botones que usan la API.
        api = {
            "view_gl_marketing_intelligence_form": ("action_analyze_ai", "action_analyze_video_ai"),
            "view_gl_contenido_flujo_form": (
                "action_generar_directo_ia", "sugerir_dias_festivos", "convertir_a_instrucciones",
                "action_refinar_directo_ia"),
        }
        for xmlid, names in api.items():
            arch = etree.fromstring(self.env.ref(f"gl_geniolibre.{xmlid}").arch_db)
            for name in names:
                nodes = arch.xpath(f"//button[@name='{name}']")
                self.assertTrue(nodes, name)
                for node in nodes:
                    self.assertTrue(node.get("invisible", "").startswith("copiar_prompts"), name)
        flow = self.env["gl.contenido.flujo"].create({"name": "Plan", "partner_id": self.partner.id})
        self.assertFalse(self.research.copiar_prompts or flow.copiar_prompts)
        self.env["res.config.settings"].create({"chatgpt_copiar_prompts": True}).execute()
        (self.research + flow.marketing_research_id).invalidate_recordset()
        flow.invalidate_recordset()
        self.assertTrue(self.research.copiar_prompts and flow.copiar_prompts)

    def test_copy_and_paste_without_api(self):
        reference = self.env["gl.marketing.reference"].create({
            "research_id": self.research.id, "name": "Reel", "url": "https://www.instagram.com/", "notes": "Pregunta."})
        self.research.action_prepare_prompt()
        self.assertIn("Pregunta.", self.research.prompt)
        reference.action_prepare_video_prompt()
        self.assertIn("Pregunta.", reference.video_prompt)
        project = self.env["project.project"].create({
            "name": "Marketing", "partner_id": self.partner.id, "project_type": "marketing", "plan_post": 1})
        flow = self.env["gl.contenido.flujo"].create({
            "name": "Plan", "partner_id": self.partner.id, "industria": "Autos",
            "date_start": "2027-01-01", "date": "2027-01-31"})
        with self.assertRaises(ValidationError):
            flow.action_preparar_prompt()
        flow.project_id = project
        flow.action_preparar_prompt()
        self.assertIn("exactamente 1 posts", flow.promtp_ideas)
        flow.promtp_respuesta = json.dumps([{"titulo": "Uno", "tipo": "post", "fecha_publicacion": "2027-01-05"}])
        flow.crear_ideas()
        flow.generate_prompt_reunion()
        self.assertIn("Uno", flow.promtp_refinamiento)
        flow.promtp_respuesta_refinamiento = json.dumps([{"id": flow.publicacion_ids.id, "titulo": "Dos"}])
        flow.aceptar_refinamiento()
        self.assertEqual(flow.publicacion_ids.titulo, "Dos")

    def test_apply_buttons_are_visible_and_explain(self):
        for xmlid, names in {
            "view_gl_marketing_intelligence_form": ("action_apply_report", "action_apply_video_analysis"),
            "view_gl_contenido_flujo_form": ("crear_ideas", "aceptar_refinamiento"),
        }.items():
            arch = etree.fromstring(self.env.ref(f"gl_geniolibre.{xmlid}").arch_db)
            for name in names:
                for node in arch.xpath(f"//button[@name='{name}']"):
                    self.assertNotIn("resp", node.get("invisible", ""), "Visible aunque no haya nada pegado")
                    self.assertTrue(node.xpath("following-sibling::field[@placeholder]"), "Arriba")
        reference = self.env["gl.marketing.reference"].create({
            "research_id": self.research.id, "name": "Reel", "url": "https://www.instagram.com/", "notes": "N"})
        flow = self.env["gl.contenido.flujo"].create({"name": "Plan", "partner_id": self.partner.id})
        for action in (self.research.action_apply_report, reference.action_apply_video_analysis,
                       flow.aceptar_refinamiento):
            with self.assertRaisesRegex(ValidationError, "Primero pega la respuesta"):
                action()

    def test_collect_button_is_next_to_what_it_reads(self):
        arch = etree.fromstring(self.env.ref("gl_geniolibre.view_gl_marketing_intelligence_form").arch_db)
        page, = arch.xpath("//page[@string='Redes y recopilación']")
        for name in ("action_collect_research", "competitor_accounts", "social_facebook", "discovery_sources"):
            self.assertEqual(len(arch.xpath(f"//*[@name='{name}']")), 1, name)
            self.assertTrue(page.xpath(f".//*[@name='{name}']"), name)

    def test_search_fields_only_when_used(self):
        arch = etree.fromstring(self.env.ref("gl_geniolibre.view_gl_marketing_intelligence_form").arch_db)
        shown = {
            source: {name for name in ("discovery_query", "youtube_channel_id", "trends_keywords", "discovery_region")
                     if not safe_eval(arch.xpath(f"//field[@name='{name}']/@invisible")[0],
                                      {"discovery_sources": source})}
            for source in ("owned", "youtube", "trends", "both")}
        self.assertEqual(shown, {
            "owned": set(), "youtube": {"discovery_query", "youtube_channel_id", "discovery_region"},
            "trends": {"trends_keywords", "discovery_region"},
            "both": {"discovery_query", "youtube_channel_id", "trends_keywords", "discovery_region"}})

    def test_old_project_report_is_gone(self):
        arch = self.env["project.project"].get_view(self.env.ref("project.edit_project").id, "form")["arch"]
        self.assertNotIn("action_generate_report", arch)
        self.assertNotIn("red_social_report_ids", self.env["project.project"]._fields)
        self.assertIn("fetch_campaigns", arch)
        self.assertTrue(self.env.ref("gl_geniolibre.gl_print_marketing_report"), "Lo usan Resúmenes y Publicaciones Pagas")

    def test_marketing_has_its_own_app(self):
        root = self.env.ref("gl_geniolibre.menu_gl_marketing_root")
        project = self.env.ref("project.menu_main_pm")
        self.assertTrue(root.web_icon_data)
        self.assertFalse(root.parent_id)
        self.assertEqual(root.group_ids, project.group_ids)
        self.assertEqual(root.child_id, self.env["ir.ui.menu"].union(*(
            self.env.ref(f"gl_geniolibre.{name}") for name in (
                "menu_gl_social_root", "menu_gl_marketing_intelligence", "menu_gl_contenido_flujo",
                "menu_project_marketing_root"))))

    def test_prompt_only_has_what_the_ai_needs(self):
        reference = self.env["gl.marketing.reference"].create({
            "research_id": self.research.id, "name": "Rival", "url": "https://www.instagram.com/rival/",
            "notes": "Publica ofertas.", "engagement_count": 7})
        prompt = self.research._build_prompt()
        for useless in ("firma_de_material", "instagram.com/rival", "null", "false"):
            self.assertNotIn(useless, prompt)
        for useful in (f'"id": {reference.id}', "Publica ofertas.", '"interacciones_reportadas": 7',
                       "No deduzcas que un contenido es viral", "Cada conclusión debe citar"):
            self.assertIn(useful, prompt)
        # Odoo sigue notando los cambios y poniendo el enlace en el informe.
        before = self.research._fingerprint()
        reference.url = "https://www.instagram.com/otro/"
        self.assertNotEqual(self.research._fingerprint(), before)
        self.research.response_json = json.dumps({
            "resumen": "R", "hallazgos": [{"texto": "H", "fuentes": [reference.id]}],
            "oportunidades": [], "recomendaciones": []})
        self.research.action_apply_report()
        self.assertIn("instagram.com/otro", self.research.report)

    def test_sources_open_their_own_form(self):
        arch = etree.fromstring(self.env.ref("gl_geniolibre.view_gl_marketing_intelligence_form").arch_db)
        self.assertFalse(arch.xpath("//field[@name='reference_ids']/list/@editable"),
                         "Una lista editable no deja llegar al análisis de cada fuente")
        self.assertTrue(arch.xpath("//field[@name='reference_ids']/form//button[@name='action_analyze_video_ai']"))

    def test_text_answers_also_have_a_prompt_to_copy(self):
        flow = self.env["gl.contenido.flujo"].create({
            "name": "Plan", "partner_id": self.partner.id, "date_start": "2027-02-01", "date": "2027-02-28"})
        self.assertFalse(flow.prompt_festivos or flow.prompt_instrucciones)
        flow.write({"industria": "Flores", "feedback_cliente": "Más rosas rojas."})
        self.assertIn("entre 01/02/2027 y 28/02/2027", flow.prompt_festivos)
        self.assertIn("Industria: Flores", flow.prompt_festivos)
        self.assertTrue(flow.prompt_instrucciones.endswith("Transcripción:\nMás rosas rojas."))
        with patch.object(type(flow), "_call_openai_chat_completion", autospec=True, return_value="Texto") as call:
            flow.sugerir_dias_festivos()
            flow.convertir_a_instrucciones()
        self.assertEqual((flow.dias_festivos_referencia, flow.anotaciones_cliente), ("Texto", "Texto"))
        for (_args, kwargs), prompt in zip(call.call_args_list, (flow.prompt_festivos, flow.prompt_instrucciones)):
            self.assertEqual(f"{kwargs['system_prompt']}\n\n{kwargs['prompt']}", prompt)

    def test_copy_buttons_live_in_their_tab(self):
        arch = etree.fromstring(self.env.ref("gl_geniolibre.view_gl_marketing_intelligence_form").arch_db)
        for name, page in (
            ("action_prepare_prompt", "Prompt para copiar"), ("action_apply_report", "Pegar respuesta"),
            ("action_prepare_video_prompt", "Prompt para copiar"), ("action_apply_video_analysis", "Pegar respuesta"),
        ):
            button, = arch.xpath(f"//button[@name='{name}']")
            self.assertEqual(button.xpath("ancestor::page[1]/@string"), [page])

    def test_chatter_is_a_setting(self):
        for xmlid in ("view_gl_marketing_intelligence_form", "view_gl_contenido_flujo_form",
                      "view_gl_contenido_propuesta_form"):
            chatter, = etree.fromstring(self.env.ref(f"gl_geniolibre.{xmlid}").arch_db).xpath("//chatter")
            self.assertEqual(chatter.get("invisible"), "not mostrar_chatter")
            self.assertEqual(chatter.getparent().tag, "sheet", "Fuera de la hoja se va al costado")
        flow = self.env["gl.contenido.flujo"].create({"name": "Plan", "partner_id": self.partner.id})
        proposal = self.env["gl.contenido.propuesta"].create({
            "flujo_id": flow.id, "titulo": "Uno", "tipo": "post", "fecha_publicacion": "2027-01-05 10:00:00"})
        self.assertFalse(self.research.mostrar_chatter or flow.mostrar_chatter or proposal.mostrar_chatter)
        self.env["res.config.settings"].create({"marketing_mostrar_chatter": True}).execute()
        self.env.invalidate_all()
        self.assertTrue(self.research.mostrar_chatter and flow.mostrar_chatter and proposal.mostrar_chatter)
