# -*- coding: utf-8 -*-
"""Métricas Sociales → Inteligencia de Marketing → Creador de Contenido."""
import json
from datetime import datetime, timedelta
from unittest.mock import patch

import requests

from lxml import etree

from odoo.exceptions import ValidationError
from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase, new_test_user


@tagged("post_install", "-at_install")
class TestMetricsToContent(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Daily = cls.env["gl.social.daily"]
        cls.last = cls.Daily._last_closed_day()
        cls.env.user.tz = "America/Lima"
        cls.partner, cls.other = cls.env["res.partner"].create([{"name": "Cliente plan"}, {"name": "Otro"}])
        cls.project = cls.env["project.project"].create({
            "name": "Marketing", "partner_id": cls.partner.id, "project_type": "marketing",
            "plan_post": 1, "plan_reel": 1, "plan_historia": 1,
        })
        now = "2026-12-20 00:00:00"
        cls.Daily.create([{
            "partner_id": cls.partner.id, "network": "facebook", "date": cls._day(ago), "fetched_at": now,
            "views": 100 if ago < 90 else 50, "views_paid": 40, "interactions": 5, "unavailable": "clicks",
        } for ago in range(180)])
        cls.Daily.create({"partner_id": cls.other.id, "network": "facebook", "date": cls.last, "fetched_at": now,
                          "views": 999999})
        # 02:00 UTC es la noche anterior en Lima.
        moment = datetime.combine(cls._day(10), datetime.min.time()) + timedelta(hours=2)
        cls.env["gl.social.post"].create([{
            "partner_id": cls.partner.id, "network": "facebook", "external_id": str(i), "fetched_at": now,
            "published_at": moment, "post_type": "photo" if i % 2 else "video", "message": f"Texto {i}",
            "views": i * 10, "interactions": i, "unavailable": "reach",
        } for i in range(12)])
        cls.flow = cls.env["gl.contenido.flujo"].create({
            "name": "Plan", "partner_id": cls.partner.id, "project_id": cls.project.id, "industria": "Autos",
            "date_start": cls.last + timedelta(days=10), "date": cls.last + timedelta(days=40),
        })
        cls.research = cls.env["gl.marketing.intelligence"].create({
            "name": "Investigación", "partner_id": cls.partner.id, "project_id": cls.project.id,
            "discovery_sources": "owned",
        })

    @classmethod
    def _day(cls, ago):
        return cls.last - timedelta(days=ago)

    def _answer(self, *kinds):
        day = self.flow.date_start.isoformat()
        return json.dumps([{"titulo": f"Idea {i}", "tipo": kind, "fecha_publicacion": day, "copy": "Hola"}
                           for i, kind in enumerate(kinds)])

    def _approve_research(self):
        self.research._run_collection()
        self.research.response_json = json.dumps({
            "resumen": "Las fotos rinden más.", "oportunidades": [], "recomendaciones": [],
            "hallazgos": [{"texto": "Fotos", "fuentes": self.research.reference_ids.ids[:1]}]})
        self.research.action_apply_report()
        self.research.action_approve()

    # ---- Resumen para la IA --------------------------------------------
    def test_ai_context(self):
        data = self.Daily._ai_context(self.partner, self._day(89), self.last)
        facebook = data["redes"]["facebook"]
        self.assertEqual((facebook["totales"]["views"], facebook["totales"]["views_organic"]), (9000, 5400))
        self.assertNotIn("clicks", facebook["totales"], "Sin dato no es cero")
        self.assertEqual(facebook["cambio_vs_periodo_anterior_pct"]["views"], 100.0)
        self.assertEqual(facebook["por_tipo"]["photo"], {
            "publicaciones": 6, "views_promedio": 60, "interactions_promedio": 6})
        self.assertEqual(list(facebook["por_hora"]), ["21:00"])
        self.assertEqual(facebook["mejores_publicaciones"][0]["texto"], "Texto 11")
        self.assertEqual(facebook["publicaciones_mas_flojas"][0]["texto"], "Texto 0")
        self.assertNotIn("reach", facebook["mejores_publicaciones"][0])
        # Sin período anterior completo no se inventa un cambio.
        older = self.Daily._ai_context(self.partner, self._day(179), self._day(90))
        self.assertNotIn("cambio_vs_periodo_anterior_pct", older["redes"]["facebook"])
        self.assertEqual(self.Daily._ai_context(self.partner, self._day(9), self.last, ["tiktok"]), {})

    def test_period_never_in_the_future(self):
        future = self.last + timedelta(days=30)
        self.assertEqual(self.Daily._ai_period(future, future), (self._day(89), self.last))
        self.assertEqual(self.Daily._ai_period(), (self._day(89), self.last))
        self.assertEqual(self.Daily._ai_period(self._day(30), self._day(5)), (self._day(30), self._day(5)))

    # ---- Inteligencia --------------------------------------------------
    def test_research_reads_saved_metrics_without_report(self):
        account = self.env["facebook.ad.account"].create({"name": "C", "account_id": "55"})
        self.partner.facebook_ad_account = account
        self.env["gl.ads.daily"].create({
            "partner_id": self.partner.id, "platform": "meta_ads", "account_id": "55", "level": "adset",
            "date": self.last, "external_id": "s", "name": "Conjunto", "campaign_external_id": "c",
            "campaign_name": "Verano", "spend": 12.5, "impressions": 100, "clicks": 4, "currency": "PEN"})
        # Un reporte suelto de la misma red solo repetiría lo mismo.
        self.env["gl.social.reports"].create({
            "partner_id": self.partner.id, "data_json": json.dumps({"facebook": {"totals": {"views": 1}}})})
        self.research._run_collection()
        refs = {ref.platform: ref for ref in self.research.reference_ids}
        self.assertEqual(set(refs), {"facebook", "meta_ads"})
        self.assertEqual(refs["facebook"].views_count, 9000)
        self.assertIn("mejores_publicaciones", refs["facebook"].notes)
        self.assertIn("Verano", refs["meta_ads"].notes)
        self.assertNotIn("999999", "".join(self.research.reference_ids.mapped("notes")))
        self.research.include_ads = False
        self.research._run_collection()
        self.assertEqual(len(self.research.reference_ids), 2, "Volver a recopilar no duplica")

    def test_collecting_the_same_keeps_the_analysis(self):
        self._approve_research()
        self.research.action_reopen()
        self.research._run_collection()
        self.assertTrue(self.research.report and self.research.response_json)
        self.Daily.search([("partner_id", "=", self.partner.id), ("date", "=", self.last)]).views = 7
        self.research._run_collection()
        self.assertFalse(self.research.report or self.research.response_json)

    def test_task_user_collects(self):
        user = new_test_user(self.env, login="gl_plan_user",
                             groups="base.group_user,gl_geniolibre.group_project_task_user")
        self.env["gl.marketing.reference"].create({
            "research_id": self.research.id, "name": "Viejo", "kind": "internal", "platform": "facebook",
            "notes": "x", "source_origin": "odoo_social_report", "external_id": "odoo-report:1:facebook"})
        with patch.object(type(self.Daily), "_ai_sync", return_value=["Facebook: token vencido"]) as sync:
            action = self.research.with_user(user).action_collect_research()
        self.assertEqual(sync.call_args.args[1:3], (self._day(89), self.last))
        self.assertIn("token vencido", action["params"]["message"])
        self.assertEqual(self.research.reference_ids.mapped("external_id"), ["odoo-metrics:facebook"])
        self.assertTrue(self.flow.with_user(user)._fill_metrics())

    # ---- Creador -------------------------------------------------------
    def test_prompt_uses_metrics_before_the_plan(self):
        self.flow.generate_prompt()
        self.assertIn("MÉTRICAS\nPeriodo: ", self.flow.promtp_ideas)
        self.assertIn("mejores_publicaciones", self.flow.promtp_ideas)
        self.assertIn(self._day(89).isoformat(), self.flow.metricas)
        # Se rehace al cambiar el cliente. Lo escrito a mano en planes viejos solo vale sin datos.
        self.flow.write({"partner_id": self.other.id, "project_id": False})
        self.flow.generate_prompt()
        self.assertNotIn("Texto 11", self.flow.promtp_ideas)
        self.Daily.search([("partner_id", "=", self.other.id)]).unlink()
        self.flow.metricas = '{"ventas": 3}'
        self.flow.generate_prompt()
        self.assertIn('MÉTRICAS\n{"ventas": 3}', self.flow.promtp_ideas)
        self.flow.metricas = "Los videos van mejor"
        self.flow.generate_prompt()
        self.assertIn("Los videos van mejor", self.flow.promtp_ideas)

    def test_clean_prompt_keeps_every_figure(self):
        self.flow.write({"usar": "Rosas rojas", "tono_comunicacion": "empatico"})
        self.flow.generate_prompt()
        prompt = self.flow.promtp_ideas
        self.assertIn("- Usar: Rosas rojas", prompt)
        self.assertIn("- Tono: Empático", prompt)
        for empty in ("- Evitar:", "- Notas:", '""}', "null", "false"):
            self.assertNotIn(empty, prompt.split("TAREA")[0])
        data = json.loads(self.flow.metricas)

        def numbers(value):
            if isinstance(value, dict):
                return [n for item in value.values() for n in numbers(item)]
            if isinstance(value, list):
                return [n for item in value for n in numbers(item)]
            return [value] if isinstance(value, (int, float)) else []
        for number in numbers(data):
            self.assertRegex(prompt, r"(?<![\d.])%s(?![\d])" % str(number).replace(".", r"\."))
        best = data["redes"]["facebook"]["mejores_publicaciones"][0]
        self.assertIn(f"{best['fecha']} | {best['tipo']} | {best['views']} | ", prompt)
        self.assertNotIn("reach", prompt.split("mejores_publicaciones:")[1].split("\n")[1], "Sin dato no es cero")
        self.assertLess(len(prompt), 5000)

    def test_clean_refine_prompt(self):
        self.flow.promtp_respuesta = self._answer("post", "reel")
        self.flow.crear_ideas()
        pub = self.flow.publicacion_ids[0]
        pub.cambios = "Más corto"
        self.flow.anotaciones_cliente = "Sin precios"
        self.flow.generate_prompt_reunion()
        prompt = self.flow.promtp_refinamiento
        for text in (f'"id": {pub.id}', '"cambios": "Más corto"', "- Anotaciones: Sin precios"):
            self.assertIn(text, prompt)
        self.assertNotIn("- Feedback del cliente:", prompt)

    def test_prompt_without_metrics(self):
        self.flow.write({"partner_id": self.other.id, "project_id": False})
        self.Daily.search([("partner_id", "=", self.other.id)]).unlink()
        self.flow.generate_prompt()
        self.assertFalse(self.flow.metricas)
        self.assertNotIn("MÉTRICAS", self.flow.promtp_ideas)

    def test_research_to_plan(self):
        with self.assertRaises(ValidationError):
            self.research.action_create_content_plan()
        self._approve_research()
        action = self.research.action_create_content_plan()
        plan = Form(self.env["gl.contenido.flujo"].with_context(**action["context"])).save()
        self.assertEqual((plan.partner_id, plan.marketing_research_id), (self.partner, self.research))
        self.assertIn(plan, self.research.content_flow_ids)
        # Al elegir el cliente se propone su investigación; al cambiarlo se suelta.
        with Form(self.env["gl.contenido.flujo"]) as form:
            form.name = "Otro plan"
            form.partner_id = self.partner
            form.project_id = self.project
            self.assertEqual(form.marketing_research_id, self.research)
            form.project_id = self.env["project.project"]
            form.partner_id = self.other
            self.assertFalse(form.marketing_research_id)
        context = self.flow.action_open_marketing_research()["context"]
        self.assertEqual(context["default_date_end"], self.last)

    def _ai(self, *answers):
        return patch.object(type(self.flow), "_call_openai_chat_completion", side_effect=answers)

    def test_wrong_ai_answer_is_corrected_by_the_ai(self):
        with self._ai(self._answer("post"), self._answer("post", "reel")) as ai:
            self.flow.action_generar_directo_ia()
        self.assertIn("reel: esperado 1", ai.call_args.kwargs["prompt"])
        self.assertEqual((self.flow.etapa, len(self.flow.publicacion_ids)), ("reunion", 2))

    def test_two_wrong_answers_keep_the_plan(self):
        with self._ai(self._answer("post", "reel")):
            self.flow.action_generar_directo_ia()
        ideas = self.flow.publicacion_ids
        self.flow.previous_stage()
        with self._ai("x", "y") as ai, self.assertRaisesRegex(ValidationError, "no se puede usar"):
            self.flow.action_generar_directo_ia()
        self.assertEqual(ai.call_count, 2)
        self.assertEqual(self.flow.publicacion_ids, ideas)
        # Sin aprobadas se puede volver a generar; con aprobadas ni se consulta.
        with self._ai(self._answer("post", "reel")):
            self.flow.action_generar_directo_ia()
        self.flow.previous_stage()
        self.flow.publicacion_ids[0].aprobado = True
        with self._ai() as ai, self.assertRaisesRegex(ValidationError, "aprobadas"):
            self.flow.action_generar_directo_ia()
        ai.assert_not_called()

    def test_refine_with_ai(self):
        with self._ai(self._answer("post", "reel")):
            self.flow.action_generar_directo_ia()
        answer = json.dumps({"publicaciones": [
            {"id": idea.id, "titulo": "Mejor", "copy": "Nuevo"} for idea in self.flow.publicacion_ids]})
        with self._ai(answer):
            self.flow.action_refinar_directo_ia()
        self.assertEqual(set(self.flow.publicacion_ids.mapped("copy")), {"Nuevo"})

    def test_ai_connection(self):
        params = self.env["ir.config_parameter"].sudo()
        params.set_str("chatgpt.api_key", "")
        call = lambda: self.flow._call_openai_chat_completion(prompt="p", system_prompt="s")
        with self.assertRaisesRegex(ValidationError, "Falta la API Key"):
            call()
        params.set_str("chatgpt.api_key", "sk-x")

        def response(status, payload):
            result = requests.Response()
            result.status_code, result._content = status, json.dumps(payload).encode()
            return result

        ok = {"choices": [{"message": {"content": "hola"}, "finish_reason": "stop"}]}
        cut = {"choices": [{"message": {"content": "ho"}, "finish_reason": "length"}]}
        no_temperature = {"error": {"message": "Unsupported value: 'temperature'"}}
        for answers, expected in (
            ([response(401, {"error": {"message": "Clave mala"}})], "código 401.*Clave mala"),
            ([requests.exceptions.ReadTimeout()], "tardó demasiado"),
            ([response(200, cut)], "cortada"),
        ):
            with patch("requests.post", side_effect=answers), self.assertRaisesRegex(ValidationError, expected):
                call()
        with patch("requests.post", side_effect=[response(400, no_temperature), response(200, ok)]) as post:
            self.assertEqual(call(), "hola")
        self.assertNotIn("temperature", post.call_args.kwargs["json"])

    def test_plan_needs_project_with_numbers(self):
        self.flow.promtp_respuesta = "[]"
        self.project.write({"plan_post": 0, "plan_reel": 0})
        with self.assertRaises(ValidationError):
            self.flow.crear_ideas()
        self.flow.project_id = False
        with self.assertRaises(ValidationError):
            self.flow.crear_ideas()

    def test_ideas_and_tasks_are_not_lost_or_duplicated(self):
        self.flow.promtp_respuesta = "```json\n%s\n```" % self._answer("post", "reel", "story")
        self.flow.crear_ideas()
        self.assertEqual(len(self.flow.publicacion_ids), 3)
        self.flow.publicacion_ids[0].aprobado = True
        with self.assertRaises(ValidationError):
            self.flow.crear_ideas()
        self.flow.action_aprobar_todas()
        self.flow.publicacion_ids[0].es_historia = True
        self.flow.etapa_perfeccionamiento()
        self.flow.generar_tareas()
        tasks = self.env["project.task"].search([("project_id", "=", self.project.id)])
        self.assertEqual(len(tasks), 4)
        self.flow.previous_stage()
        self.flow.generar_tareas()
        # Un plan de antes, sin la tarea guardada, tampoco duplica.
        self.flow.publicacion_ids.write({"tarea_id": False, "tarea_historia_id": False})
        self.flow.generar_tareas()
        self.assertEqual(self.env["project.task"].search_count([("project_id", "=", self.project.id)]), 4)
        self.assertEqual(self.flow.publicacion_ids.tarea_id | self.flow.publicacion_ids.tarea_historia_id, tasks)
        Task = self.env["project.task"]
        other = Task.create({"name": "Ajena", "project_id": self.project.id})
        self.assertEqual(Task.search(self.flow.action_ver_tareas()["domain"]), tasks, "Solo las de este plan")
        self.flow.publicacion_ids.write({"tarea_id": False, "tarea_historia_id": False})
        self.assertIn(other, Task.search(self.flow.action_ver_tareas()["domain"]), "Plan antiguo: las del proyecto")

    def test_back_to_proposals_from_ideas(self):
        self.flow.action_ir_a_propuestas()
        self.assertEqual(self.flow.etapa, "ideas", "Sin propuestas no hay a dónde ir")
        self.flow.promtp_respuesta = self._answer("post", "reel")
        self.flow.crear_ideas()
        self.flow.action_aprobar_todas()
        pubs = self.flow.publicacion_ids
        self.flow.previous_stage()
        self.assertEqual((self.flow.etapa, self.flow.publicacion_ids), ("ideas", pubs), "Volver no borra nada")
        self.assertTrue(all(pubs.mapped("aprobado")))
        self.flow.action_ir_a_propuestas()
        self.assertEqual((self.flow.etapa, self.flow.publicacion_ids), ("reunion", pubs))

    def test_progress_is_only_replaced_after_confirming(self):
        self.flow.promtp_respuesta = self._answer("post", "reel")
        self.flow.crear_ideas()
        self.flow.action_aprobar_todas()
        self.flow.publicacion_ids[0].es_historia = True
        self.flow.generar_tareas()
        old, tasks = self.flow.publicacion_ids, self.flow.publicacion_ids.tarea_id
        self.assertTrue(tasks)
        for stage in ("refinar", "reunion", "ideas"):
            self.flow.previous_stage()
            self.assertEqual(self.flow.etapa, stage)
        self.flow.action_preparar_prompt()
        with self.assertRaisesRegex(ValidationError, "con tarea creada"):
            self.flow.crear_ideas()
        confirmed = self.flow.with_context(reemplazar_avance=True)
        self.flow.promtp_respuesta = "no es json"
        with self.assertRaises(ValidationError):
            confirmed.crear_ideas()
        self.assertEqual(self.flow.publicacion_ids, old, "Una respuesta mala no borra lo avanzado")
        self.flow.promtp_respuesta = self._answer("post", "reel")
        confirmed.crear_ideas()
        self.assertFalse(old.exists())
        self.assertFalse(self.flow.ideas_bloqueadas)
        self.assertEqual(tasks.exists(), tasks, "Las tareas siguen en el proyecto")

    def test_replacing_buttons_ask_first(self):
        arch = etree.fromstring(self.env.ref("gl_geniolibre.view_gl_contenido_flujo_form").arch_db)
        buttons = arch.xpath("//button[contains(@context, 'reemplazar_avance')]")
        self.assertEqual({b.get("name") for b in buttons}, {"crear_ideas", "action_generar_directo_ia"})
        for button in buttons:
            self.assertIn("No se puede deshacer", button.get("confirm"))
        back, = arch.xpath("//button[@name='previous_stage']")
        self.assertEqual(back.get("invisible"), "etapa == 'ideas'")

    def test_progress(self):
        self.flow.promtp_respuesta = self._answer("post", "reel")
        self.flow.crear_ideas()
        self.assertEqual(self.flow.avance, "Aprobadas: 0 de 2 · Historias: 0 de 1")
        self.flow.publicacion_ids[0].write({"aprobado": True, "es_historia": True})
        self.assertEqual(self.flow.avance, "Aprobadas: 1 de 2 · Historias: 1 de 1")

    def test_prepare_prompt_keeps_the_tab(self):
        close = {"type": "ir.actions.act_window_close"}
        self.assertEqual(self.flow.action_preparar_prompt()["params"]["next"], close)
        self.flow.promtp_respuesta = self._answer("post", "reel")
        self.flow.crear_ideas()
        self.assertEqual(self.flow.generate_prompt_reunion()["params"]["next"], close)
