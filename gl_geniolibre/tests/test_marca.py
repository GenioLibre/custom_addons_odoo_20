# -*- coding: utf-8 -*-
"""Marca del cliente → prompt de imagen → vista previa en la tarea."""
import os
import subprocess
import tempfile
from io import BytesIO

from PIL import Image

from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user


@tagged("post_install", "-at_install")
class TestMarca(TransactionCase):

    def setUp(self):
        super().setUp()
        self.partner = self.env["res.partner"].create({"name": "Florería Rosa"})
        project = self.env["project.project"].create({
            "name": "Marketing", "partner_id": self.partner.id, "project_type": "marketing",
            "plan_post": 2, "plan_reel": 0, "plan_historia": 1})
        self.flow = self.env["gl.contenido.flujo"].create({
            "name": "Plan", "partner_id": self.partner.id, "project_id": project.id,
            "publico_objetivo": "Parejas", "evitar": "Fotos oscuras"})
        self.post, self.carousel = self.env["gl.contenido.propuesta"].create([{
            "flujo_id": self.flow.id, "titulo": "Post 01 - Rosas frescas", "tipo": "post",
            "fecha_publicacion": "2027-01-05 15:00:00", "texto_en_diseno": "Rosas en 2 horas",
            "cambios": "Fondo blanco", "es_historia": True, "aprobado": True,
        }, {
            "flujo_id": self.flow.id, "titulo": "Post 02 (Carrusel) - Tulipanes", "tipo": "carrusel",
            "fecha_publicacion": "2027-01-06 15:00:00", "aprobado": True}])

    def test_project_instructions_need_the_guide(self):
        self.assertIn("HEX", self.partner.prompt_leer_manual)
        self.assertIn("Sugerido:", self.partner.prompt_leer_manual)
        self.assertFalse(self.partner.instrucciones_proyecto)
        self.assertTrue(self.post.falta_guia_marca)
        self.partner.guia_marca = "COLORES: #E4002B"
        self.assertIn("#E4002B", self.partner.instrucciones_proyecto)
        self.assertIn("Florería Rosa", self.partner.instrucciones_proyecto)
        self.assertFalse(self.post.falta_guia_marca)

    def test_image_prompt(self):
        prompt = self.post.prompt_imagen
        for text in ("4:5", "Idea: Rosas frescas\n", "TEXTO EN LA IMAGEN\nRosas en 2 horas\n", "Fondo blanco",
                     "Parejas", "Fotos oscuras", "No dibujes logotipos"):
            self.assertIn(text, prompt)
        self.assertNotIn("lámina, en orden", prompt)
        self.assertNotIn("False", prompt)
        self.assertIn("lámina, en orden", self.carousel.prompt_imagen)
        self.assertIn("TEXTO EN LA IMAGEN\nNinguno.", self.carousel.prompt_imagen)
        self.post.tipo = "reel"
        self.assertIn("Haz solo la portada", self.post.prompt_imagen)
        self.post.tipo = "story"
        self.assertIn("9:16", self.post.prompt_imagen)

    def test_ideas_ask_for_material_direction(self):
        self.flow.write({"industria": "Flores", "date_start": "2027-01-01", "date": "2027-01-31"})
        self.carousel.aprobado = False
        self.flow.generate_prompt()
        self.assertNotIn("MARCA (", self.flow.promtp_ideas)
        self.partner.guia_marca = "COLORES: #E4002B"
        self.flow.generate_prompt()
        self.flow.generate_prompt_reunion()
        for prompt in (self.flow.promtp_ideas, self.flow.promtp_refinamiento):
            for text in ("Escena:", "Lámina 1", "Toma 1 (8 s)", "#E4002B"):
                self.assertIn(text, prompt)
            self.assertTrue(prompt.index("MATERIAL (") < prompt.index("Responde SOLO este JSON"))

    def test_designer_sees_the_material_in_the_task(self):
        self.post.write({"descripcion": "Vender rosas", "recomendaciones": "Escena: florista en su taller"})
        self.flow.generar_tareas()
        self.assertEqual(self.post.tarea_id.objetivo, "Vender rosas\n\nMATERIAL\nEscena: florista en su taller")
        self.assertFalse(self.carousel.tarea_id.objetivo)

    def test_material_as_list_or_with_line_breaks(self):
        self.flow.write({"date_start": "2027-01-01", "date": "2027-01-31"})
        self.flow.with_context(reemplazar_avance=True).publicacion_ids.unlink()
        self.flow.promtp_respuesta = """[
            {"titulo": "A", "tipo": "carrusel", "fecha_publicacion": "2027-01-05 10:00:00", "copy": "Uno
Dos", "texto_en_diseno": ["Lámina 1: Hola", "Lámina 2: Chau"],
             "recomendaciones": {"Estilo": "claro", "Láminas": ["taller", "flores"], "Audio": null}},
            {"titulo": "B", "tipo": "post", "fecha_publicacion": "2027-01-06 10:00:00", "copy": "x",
             "recomendaciones": "Escena: taller"}]"""
        self.flow.crear_ideas()
        first, second = self.flow.publicacion_ids
        self.assertEqual(first.copy, "Uno\nDos")
        self.assertEqual(first.texto_en_diseno, "Lámina 1: Hola\nLámina 2: Chau")
        self.assertEqual(first.recomendaciones, "Estilo: claro\nLáminas:\ntaller\nflores")
        self.assertEqual(second.recomendaciones, "Escena: taller")

    def _image(self, pub, color):
        output = BytesIO()
        Image.new("RGBA", (8, 10), color).save(output, "PNG")
        return self.env["ir.attachment"].create({
            "name": "chatgpt.png", "raw": output.getvalue(), "res_model": pub._name, "res_id": pub.id})

    def test_preview_goes_to_the_task_files(self):
        self.assertFalse(self.post.vista_previa_url)
        self.post.vista_previa_ids = self._image(self.post, (255, 0, 0, 255))
        self.assertEqual(self.post.vista_previa_url, f"/web/image/{self.post.vista_previa_ids.id}")
        self.carousel.vista_previa_ids = (
            self._image(self.carousel, (0, 0, 0, 0)) | self._image(self.carousel, (0, 0, 255, 255)))
        user = new_test_user(self.env, "marca_user", groups="project.group_project_user,gl_geniolibre.group_project_task_user")
        self.flow.with_user(user).generar_tareas()
        for task in (self.post.tarea_id, self.post.tarea_historia_id):
            self.assertEqual(task.adjuntos_ids.mapped("mimetype"), ["image/jpeg"], task.name)
        slides = self.carousel.tarea_id._get_ordered_attachments()
        self.assertEqual(slides.mapped("name"), ["vista_previa_1.jpg", "vista_previa_2.jpg"])
        with Image.open(BytesIO(slides[0].raw)) as image:
            self.assertEqual(image.getpixel((0, 0)), (255, 255, 255), "Lo transparente queda blanco, no negro")
        # El diseño final no se pisa si se generan tareas otra vez, y la copia no depende de la propuesta.
        final = self.env["ir.attachment"].create({"name": "final.jpg", "raw": b"x"})
        task = self.post.tarea_id
        task.adjuntos_ids = final
        self.flow.generar_tareas()
        self.assertEqual(task.adjuntos_ids, final)
        self.carousel.unlink()
        self.assertEqual(len(slides.exists()), 2)

    def test_video_task_is_not_approved_with_the_preview(self):
        self.post.vista_previa_ids = self._image(self.post, (255, 0, 0, 255))
        self.flow.generar_tareas()
        story = self.post.tarea_historia_id
        with self.assertRaisesRegex(ValidationError, "MP4"):
            story.state = "03_approved"

    def test_one_video_prompt_per_shot(self):
        self.assertFalse(self.post.prompt_clip_1, "Solo los reels")
        self.post.write({"tipo": "reel", "recomendaciones": (
            "Portada: ramo gigante\n**Siempre igual:** florista de 40 años\nmandil verde\n"
            "- Toma 1 (8 s): arma un ramo.\nDice: «Hola».\nToma 2: entrega el ramo\nAudio: piano\nDuración total: 16 s")})
        first, second = self.post.prompt_clip_1, self.post.prompt_clip_2
        self.assertIn("TOMA\n(8 s): arma un ramo.\nDice: «Hola».\n\n", first)
        self.assertIn("TOMA\nentrega el ramo\n\n", second)
        for clip in (first, second):
            for text in ("9:16", "florista de 40 años mandil verde", "Fotos oscuras", "Fondo blanco", "Sin subtítulos"):
                self.assertIn(text, clip)
            for text in ("ramo gigante", "piano", "16 s"):
                self.assertNotIn(text, clip)
        self.assertFalse(self.post.prompt_clip_3)
        self.post.recomendaciones = "Video del taller"
        self.assertIn("Video del taller", self.post.prompt_clip_1)
        self.assertFalse(self.post.prompt_clip_2)

    def test_prompt_for_the_whole_reel(self):
        self.assertFalse(self.post.prompt_reel, "Solo los reels")
        self.partner.guia_marca = "COLORES: #E4002B"
        self.post.write({"tipo": "reel", "copy": "1. Hook: ¿Olvidaste la fecha?", "recomendaciones": "Toma 1: ramo"})
        for text in ("9:16", "Idea: Rosas frescas", "¿Olvidaste la fecha?", "Toma 1: ramo", "#E4002B", "Fondo blanco",
                     "Fotos oscuras", "entre 20 y 35 segundos"):
            self.assertIn(text, self.post.prompt_reel)
        self.assertNotIn("False", self.post.prompt_reel)
        self.post.recomendaciones = "Toma 1: ramo\nDuración total: 22 s"
        self.assertNotIn("entre 20 y 35", self.post.prompt_reel, "Manda la duración del guion")

    def test_reel_cover_and_video_reach_the_task(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "reel.mp4")
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=90x160:d=1", path],
                           check=True)
            with open(path, "rb") as video_file:
                raw = video_file.read()
        cover = self._image(self.post, (255, 0, 0, 255))
        video = self.env["ir.attachment"].create({
            "name": "reel.mp4", "raw": raw, "mimetype": "video/mp4", "res_model": self.post._name, "res_id": self.post.id})
        self.post.write({"tipo": "reel", "vista_previa_ids": [(6, 0, (video | cover).ids)]})
        self.assertEqual(self.post.vista_previa_url, f"/web/image/{cover.id}")
        user = new_test_user(self.env, "reel_user",
                             groups="project.group_project_user,gl_geniolibre.group_project_task_user")
        self.flow.with_user(user).generar_tareas()
        task, story = self.post.tarea_id, self.post.tarea_historia_id
        self.assertEqual(task.tipo, "video_reels")
        self.assertTrue(task.imagen_portada)
        for record in (task, story):
            self.assertEqual(record.adjuntos_ids.mapped("mimetype"), ["video/mp4"])
            self.assertNotEqual(record.adjuntos_ids, video, "Es una copia: no depende de la propuesta")
        task.state = "03_approved"

    def test_reel_with_only_the_cover(self):
        self.post.tipo = "reel"
        self.post.vista_previa_ids = self._image(self.post, (255, 0, 0, 255))
        self.flow.generar_tareas()
        self.assertTrue(self.post.tarea_id.imagen_portada)
        self.assertFalse(self.post.tarea_id.adjuntos_ids)

    def test_a_file_that_is_not_an_image_is_skipped(self):
        self.post.vista_previa_ids = self.env["ir.attachment"].create({"name": "nota.txt", "raw": b"hola"})
        self.flow.generar_tareas()
        self.assertFalse(self.post.tarea_id.adjuntos_ids)
