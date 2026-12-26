# -*- coding: utf-8 -*-
"""Pruebas de análisis sin acceso a APIs de terceros."""
import json
from unittest.mock import patch

from lxml import etree

from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.safe_eval import safe_eval


@tagged("post_install", "-at_install")
class TestGlMarketingVideoAnalysis(TransactionCase):

    def setUp(self):
        super().setUp()
        self.partner = self.env["res.partner"].create({"name": "Marca de prueba"})
        self.research = self.env["gl.marketing.intelligence"].create({
            "name": "Investigación integrada", "partner_id": self.partner.id,
            "industry": "Educación de conductores",
        })
        self.ref = self.env["gl.marketing.reference"].create({
            "research_id": self.research.id, "name": "Video de referencia A",
            "url": "https://www.youtube.com/watch?v=AAAAAAAAAAA",
            "kind": "viral", "platform": "youtube",
            "notes": "El título contiene una pregunta sobre conducción.",
            "views_count": 500, "engagement_count": 15,
        })
        self.competitor = self.env["gl.marketing.reference"].create({
            "research_id": self.research.id, "name": "Competidor B",
            "url": "https://www.youtube.com/watch?v=BBBBBBBBBBB",
            "kind": "competitor", "platform": "youtube",
            "notes": "Descripción del canal aportada por un miembro del equipo.",
        })
        self.valid_analysis = {
            "resumen": "Evidencia limitada al título.",
            "hook": "Pregunta en el título; no se ha observado el inicio real.",
            "estructura": "No disponible con la evidencia actual.",
            "cta": "No disponible con la evidencia actual.",
            "formato": "Video público de YouTube; edición no verificada.",
            "oportunidad": "Probar un video original con una pregunta distinta.",
            "limitaciones": "No hay transcripción ni observación visual.",
        }

    def _analyze_manually(self):
        self.assertIn("No accediste al enlace", self.ref._video_prompt())
        self.ref.video_response_json = json.dumps(self.valid_analysis, ensure_ascii=False)
        self.ref.action_apply_video_analysis()

    def test_reference_analysis_reaches_research_prompt(self):
        self._analyze_manually()
        self.assertTrue(self.ref.video_analysis_current)
        self.assertEqual(self.ref.video_analysis_state, "analyzed")
        prompt = self.research._build_prompt()
        self.assertIn("analisis_estructurado", prompt)
        self.assertIn("Probar un video original", prompt)

    def test_new_notes_make_the_analysis_stale(self):
        self._analyze_manually()
        self.ref.notes = "Nueva información observada"
        self.assertFalse(self.ref.video_analysis_current)
        self.assertIn('"analisis_estado": "desactualizado"', self.research._build_prompt())

    def test_analysis_only_blocked_when_approved(self):
        for state in ("draft", "analyzed"):
            self.research.state = state
            self.ref.action_prepare_video_prompt()
        self.assertTrue(self.ref.video_prompt)
        self.research.state = "approved"
        with self.assertRaises(ValidationError):
            self.ref.action_prepare_video_prompt()

    def test_watch_prompt(self):
        Ref = self.env["gl.marketing.reference"]
        self.assertIn("el video que adjunto", Ref.new({"url": "https://www.instagram.com/reel/a/"}).watch_prompt)
        self.assertIn("adjunto", Ref.new({}).watch_prompt)
        prompt = Ref.new({"url": "https://youtu.be/abc"}).watch_prompt
        self.assertIn("enlace: https://youtu.be/abc", prompt)
        for part in ("TRANSCRIPCIÓN", "OBSERVACIONES VISUALES"):
            self.assertIn(part, prompt)

    def test_new_source_knows_its_research(self):
        # Los botones guardan la fuente nueva antes que la investigación.
        arch = etree.fromstring(self.env.ref("gl_geniolibre.view_gl_marketing_intelligence_form").arch_db)
        self.assertIn("'default_research_id': id", arch.xpath("//field[@name='reference_ids']/@context")[0])

    def test_video_tabs_only_for_videos(self):
        arch = etree.fromstring(self.env.ref("gl_geniolibre.view_gl_marketing_intelligence_form").arch_db)
        form, = arch.xpath("//field[@name='reference_ids']/form")
        rule = form.find(".//notebook").get("invisible")
        self.assertIn(f"({rule})", form.xpath(".//button[@name='action_analyze_video_ai']/@invisible")[0])

        def hidden(**values):
            return bool(safe_eval(rule, {
                "kind": "competitor", "video_analysis_state": "pending", "transcript_text": False,
                "visual_description": False, **values}))
        self.assertTrue(hidden())
        self.assertTrue(hidden(kind="trend"))
        self.assertFalse(hidden(kind="viral"))
        self.assertFalse(hidden(transcript_text="Hola"), "Lo ya cargado no se esconde")
        self.assertFalse(hidden(video_analysis_state="analyzed"))

    def test_analyze_with_mocked_api(self):
        with patch.object(
            type(self.env["gl.contenido.flujo"]), "_call_openai_chat_completion",
            return_value=json.dumps(self.valid_analysis, ensure_ascii=False),
        ) as mocked:
            self.ref.action_analyze_video_ai()
            mocked.assert_called_once()
        self.assertTrue(self.ref.video_analysis_current)
        self.assertIn("Oportunidad original", self.ref.video_analysis_report)

    def test_research_analysis_retries_with_the_reason(self):
        good = json.dumps({"resumen": "Poca evidencia.", "oportunidades": [], "recomendaciones": [],
                           "hallazgos": [{"texto": "Pregunta", "fuentes": [self.ref.id]}]})
        with patch.object(type(self.env["gl.contenido.flujo"]), "_call_openai_chat_completion",
                          side_effect=["no es json", good]) as mocked:
            self.research.action_analyze_ai()
        self.assertIn("no es json", mocked.call_args.kwargs["prompt"])
        self.assertEqual((self.research.state, self.research.response_json), ("analyzed", good))

    def test_invalid_json_rejected(self):
        missing_key = dict(self.valid_analysis)
        missing_key.pop("limitaciones")
        self.ref.video_response_json = json.dumps(missing_key)
        with self.assertRaises(ValidationError):
            self.ref.action_apply_video_analysis()
        self.assertEqual(self.ref.video_analysis_state, "pending")

    def test_approved_report_invalidates_when_transcript_changes(self):
        self._analyze_manually()
        self.research.response_json = json.dumps({
            "resumen": "Muestra pequeña; no demuestra viralidad.",
            "hallazgos": [{"texto": "El título contiene una pregunta.", "fuentes": [self.ref.id]}],
            "oportunidades": [{"texto": "Probar otro hook original.", "fuentes": [self.ref.id]}],
            "recomendaciones": [{"texto": "Revisar la respuesta de la audiencia.", "fuentes": [self.ref.id]}],
        }, ensure_ascii=False)
        self.research.action_apply_report()
        self.research.action_approve()
        self.assertIn("Muestra pequeña", self.research.get_strategy_context(self.partner)["informe"])
        self.ref.transcript_text = "Transcripción distinta añadida después de aprobar."
        self.assertFalse(self.ref.video_analysis_current)
        with self.assertRaises(ValidationError):
            self.research.get_strategy_context(self.partner)

    def test_cannot_analyze_approved_research(self):
        self.research.response_json = json.dumps({
            "resumen": "Solo metadatos disponibles.",
            "hallazgos": [], "oportunidades": [], "recomendaciones": [],
        })
        self.research.action_apply_report()
        self.research.action_approve()
        with self.assertRaises(ValidationError):
            self.ref.action_analyze_video_ai()
