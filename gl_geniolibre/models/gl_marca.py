# -*- coding: utf-8 -*-
"""Marca del cliente y vistas previas de las propuestas, copiando y pegando con la IA del equipo."""
import re
from io import BytesIO

from PIL import Image

from odoo import api, fields, models
from odoo.tools.binary import BinaryBytes

from .gl_contenido_flujo import titulo_sin_numero

PROMPT_LEER_MANUAL = """Lee completo el manual de marca en PDF que está en este Proyecto, incluidas sus imágenes. Escribe una guía visual corta para crear piezas de redes sociales.

Usa estos títulos:
COLORES: principales y secundarios, con su código HEX y para qué se usa cada uno.
LETRAS: tipografías de títulos y de textos. Si no son comunes, describe cómo se ven.
FOTOGRAFÍA E ILUSTRACIÓN: tipo de imagen, luz, encuadre y personas.
COMPOSICIÓN: márgenes, fondos, formas y elementos gráficos.
TONO VISUAL: tres a cinco palabras.
PROHIBIDO: lo que el manual no permite.

Reglas:
- Lo que dice o muestra el manual va tal cual. No inventes códigos de color.
- Lo que el manual no trae, complétalo mirando los diseños de ejemplo de este Proyecto. Si no hay, propón algo que combine con los colores y el rubro. Empieza cada una de esas líneas con "Sugerido:". No escribas "No indicado".
- No describas el logo ni sus versiones: lo agrega el diseñador.
- Escribe instrucciones concretas, útiles para generar una imagen.
- Responde solo la guía, en texto simple y en español, con un máximo de 3500 caracteres."""

MAX_CLIPS = 7

FORMATOS = {
    "post": "Post vertical 4:5 (1080 x 1350)",
    "carrusel": "Carrusel vertical 4:5 (1080 x 1350)",
    "story": "Historia vertical 9:16 (1080 x 1920)",
    "reel": "Portada de reel vertical 9:16 (1080 x 1920)",
}


class ResPartner(models.Model):
    _inherit = "res.partner"

    manual_marca = fields.Binary("Manual de marca (PDF)", attachment=True, copy=False)
    manual_marca_nombre = fields.Char("Nombre del manual", copy=False)
    guia_marca = fields.Text("Guía de marca", copy=False)
    prompt_leer_manual = fields.Text(compute="_compute_prompt_leer_manual")
    instrucciones_proyecto = fields.Text(compute="_compute_instrucciones_proyecto")

    def _compute_prompt_leer_manual(self):
        self.prompt_leer_manual = PROMPT_LEER_MANUAL

    @api.depends("guia_marca", "name")
    def _compute_instrucciones_proyecto(self):
        for partner in self:
            guia = (partner.guia_marca or "").strip()
            partner.instrucciones_proyecto = guia and (
                f"Eres el diseñador gráfico de {partner.name}. En este Proyecto creas vistas previas de piezas "
                "para redes sociales. Un diseñador las termina después.\n\n"
                f"GUÍA DE MARCA\n{guia}\n\n"
                "CÓMO TRABAJAR\n"
                "- Cada mensaje trae una pieza. Genera la imagen directamente, sin explicaciones ni preguntas.\n"
                "- Respeta siempre la guía de marca. Si la pieza pide algo contrario, gana la guía.\n"
                "- Si hay diseños de ejemplo en el Proyecto, sigue su estilo sin copiarlos.\n"
                "- Escribe solo el texto indicado, con la misma ortografía. No agregues precios, teléfonos ni datos.\n"
                "- No dibujes logotipos: los agrega el diseñador.")


class GeneradorContenidoPropuesta(models.Model):
    _inherit = "gl.contenido.propuesta"

    prompt_imagen = fields.Text(compute="_compute_prompt_imagen")
    falta_guia_marca = fields.Boolean(compute="_compute_prompt_imagen")
    vista_previa_ids = fields.Many2many(
        "ir.attachment", "gl_propuesta_vista_previa_rel", "propuesta_id", "attachment_id",
        string="Vista previa", copy=False,
        help="Muestra para el cliente y el diseñador. Al generar tareas pasa a los adjuntos de la tarea.")
    # Para IA que arman el reel entero desde un solo texto (InVideo, HeyGen...).
    prompt_reel = fields.Text(compute="_compute_prompt_reel")
    # Uno por toma, para copiarlos de a uno en Flow u otra IA de video.
    prompt_clip_1 = fields.Text(compute="_compute_prompt_clips")
    prompt_clip_2 = fields.Text(compute="_compute_prompt_clips")
    prompt_clip_3 = fields.Text(compute="_compute_prompt_clips")
    prompt_clip_4 = fields.Text(compute="_compute_prompt_clips")
    prompt_clip_5 = fields.Text(compute="_compute_prompt_clips")
    prompt_clip_6 = fields.Text(compute="_compute_prompt_clips")
    prompt_clip_7 = fields.Text(compute="_compute_prompt_clips")
    vista_previa_url = fields.Char("Imagen", compute="_compute_vista_previa_url")

    @api.depends(
        "titulo", "tipo", "descripcion", "texto_en_diseno", "recomendaciones", "cambios",
        "flujo_id.partner_id.guia_marca", "flujo_id.publico_objetivo", "flujo_id.tono_comunicacion",
        "flujo_id.evitar")
    def _compute_prompt_imagen(self):
        for pub in self:
            flujo = pub.flujo_id
            pub.falta_guia_marca = not (flujo.partner_id.guia_marca or "").strip()
            tono = dict(flujo._fields["tono_comunicacion"]._description_selection(self.env)).get(
                flujo.tono_comunicacion)
            texto = (pub.texto_en_diseno or "").strip()
            pub.prompt_imagen = (
                "Crea la vista previa de esta pieza para redes sociales, según las instrucciones de este Proyecto.\n\n"
                + flujo._prompt_section("PIEZA", [
                    ("Cliente", flujo.partner_id.name),
                    ("Formato", FORMATOS.get(pub.tipo, FORMATOS["post"])),
                    ("Idea", titulo_sin_numero(pub.titulo)),
                    ("Descripción", pub.descripcion),
                    ("Dirección del material", pub.recomendaciones),
                    ("Cambios pedidos, tienen prioridad", pub.cambios),
                    ("Público", flujo.publico_objetivo),
                    ("Tono", tono),
                    ("Evitar", flujo.evitar),
                ])
                + (f"TEXTO EN LA IMAGEN\n{texto}\n\n" if texto else "TEXTO EN LA IMAGEN\nNinguno.\n\n")
                + "REGLAS\n"
                + ("- Haz una imagen por lámina, en orden y con el mismo estilo.\n" if pub.tipo == "carrusel" else "")
                + ("- Haz solo la portada. Las tomas son para el video: no las dibujes.\n" if pub.tipo == "reel" else "")
                + "- Escribe solo ese texto, con la misma ortografía. Si dice «Título:» o «Lámina 1:», "
                  "es una indicación: no la escribas.\n"
                  "- Texto grande y legible en el celular, lejos de los bordes.\n"
                  "- No dibujes logotipos: los agrega el diseñador.")

    @api.depends("vista_previa_ids")
    def _compute_vista_previa_url(self):
        for pub in self:
            image = pub.vista_previa_ids.filtered(lambda a: (a.mimetype or "").startswith("image/"))[:1]
            pub.vista_previa_url = f"/web/image/{image.id}" if image else False

    @api.depends(
        "tipo", "titulo", "descripcion", "texto_en_diseno", "copy", "recomendaciones", "cambios",
        "flujo_id.partner_id.guia_marca", "flujo_id.publico_objetivo", "flujo_id.tono_comunicacion",
        "flujo_id.evitar")
    def _compute_prompt_reel(self):
        for pub in self:
            if pub.tipo != "reel":
                pub.prompt_reel = False
                continue
            flujo = pub.flujo_id
            tono = dict(flujo._fields["tono_comunicacion"]._description_selection(self.env)).get(
                flujo.tono_comunicacion)
            material, guion = (pub.recomendaciones or "").strip(), (pub.copy or "").strip()
            con_duracion = re.search(r"duración total", material, re.IGNORECASE)
            pub.prompt_reel = (
                "Crea un reel completo y listo para publicar: video vertical 9:16 con voz, subtítulos, música y edición.\n\n"
                + flujo._prompt_section("REEL", [
                    ("Cliente", flujo.partner_id.name),
                    ("Idea", titulo_sin_numero(pub.titulo)),
                    ("Descripción", pub.descripcion),
                    ("Frase de la portada", pub.texto_en_diseno),
                    ("Cambios pedidos, tienen prioridad", pub.cambios),
                    ("Público", flujo.publico_objetivo),
                    ("Tono", tono),
                    ("Evitar", flujo.evitar),
                ])
                + (f"GUION\n{guion}\n\n" if guion else "")
                + (f"TOMAS Y AUDIO\n{material}\n\n" if material else "")
                + flujo._prompt_brand()
                + "REGLAS\n"
                + ("" if con_duracion else "- Dura entre 20 y 35 segundos.\n")
                + "- Engancha en los primeros 3 segundos y termina con el llamado a la acción.\n"
                  "- Voz y subtítulos en español latino, con ortografía correcta. No leas en voz alta los nombres de "
                  "las etapas (Hook, Problema, CTA), los hashtags ni las indicaciones.\n"
                  "- La voz resume el guion para que quepa en la duración.\n"
                  "- Subtítulos grandes, lejos de los bordes. Música suave que no tape la voz.\n"
                  "- No inventes datos, precios, resultados ni testimonios. No dibujes logotipos: los agrega el editor.")

    @api.depends("tipo", "titulo", "descripcion", "recomendaciones", "cambios", "flujo_id.evitar")
    def _compute_prompt_clips(self):
        for pub in self:
            clips = pub._clips() if pub.tipo == "reel" else []
            for number in range(1, MAX_CLIPS + 1):
                pub[f"prompt_clip_{number}"] = clips[number - 1] if number <= len(clips) else False

    def _clips(self):
        """Un prompt por toma: las IA de video hacen clips cortos y no recuerdan el anterior."""
        self.ensure_one()
        common, shots, target = [], [], None
        for line in (self.recomendaciones or "").splitlines():
            line = line.strip(" -•*\t").replace("**", "")
            if re.match(r"toma\s*\d+", line, re.IGNORECASE):
                shots.append([re.sub(r"^toma\s*\d+\s*[:.\-–]?\s*", "", line, flags=re.IGNORECASE)])
                target = shots[-1]
            elif re.match(r"(portada|audio|duración)\b", line, re.IGNORECASE):
                target = []  # La portada va en su propio prompt; audio y duración son de la edición.
            elif re.match(r"(siempre igual|personajes?|lugar|estilo)\b", line, re.IGNORECASE):
                target = common
                common.append(re.sub(r"^siempre igual\s*:?\s*", "", line, flags=re.IGNORECASE))
            elif line and target is not None:
                target.append(line)
        if not shots:  # Propuestas anteriores, sin tomas.
            shots = [[self.descripcion or titulo_sin_numero(self.titulo), self.recomendaciones or ""]]
            common = []
        flujo = self.flujo_id
        return [
            "Video vertical 9:16, realista, de un solo plano continuo.\n\n"
            + "TOMA\n" + "\n".join(filter(None, shot)).strip() + "\n\n"
            + flujo._prompt_section("CONTEXTO", [
                ("Siempre igual en todos los clips", " ".join(common)),
                ("Cambios pedidos, tienen prioridad", self.cambios),
                ("Evitar", flujo.evitar),
            ])
            + "REGLAS\n"
              "- Si alguien habla, lo hace en español latino y dice solo la frase indicada.\n"
              "- Sin subtítulos, textos, letreros ni logos: se agregan en la edición.\n"
              "- Movimiento natural; manos y rostros correctos."
            for shot in shots[:MAX_CLIPS]]

    def _pasar_vista_previa(self, task):
        """Copia las muestras a la tarea, sin tocar una que ya tiene archivos o está aprobada.
        Reel: la miniatura va de portada y el MP4 a los adjuntos. Lo demás, a los adjuntos en JPG,
        que es lo que aceptan la tarea e Instagram."""
        self.ensure_one()
        if task.state == "03_approved":
            return
        previews = self.vista_previa_ids.sorted("id")
        videos = previews.filtered(lambda a: a.mimetype == "video/mp4") if task.tipo != "feed" else previews.browse()
        images = [image for image in map(self._vista_previa_jpg, previews - videos) if image]
        if task.tipo == "video_reels":
            if images and not task.imagen_portada:
                task.imagen_portada = BinaryBytes(images[0])
            images = []
        if task.adjuntos_ids:
            return
        owner = {"res_model": "project.task", "res_id": task.id}
        if videos:
            task.adjuntos_ids = self.env["ir.attachment"].union(
                *(video.copy({"name": video.name, **owner}) for video in videos))
        elif images:
            task.adjuntos_ids = self.env["ir.attachment"].create([
                {"name": f"vista_previa_{number}.jpg", "raw": image, "mimetype": "image/jpeg", **owner}
                for number, image in enumerate(images, start=1)])

    @staticmethod
    def _vista_previa_jpg(attachment):
        try:
            with Image.open(BytesIO(attachment.raw or b"")) as source:
                image = source.convert("RGBA")
        except (OSError, ValueError):
            return None  # No es una imagen: queda solo en la propuesta.
        page = Image.new("RGB", image.size, "white")
        page.paste(image, mask=image.getchannel("A"))
        output = BytesIO()
        page.save(output, "JPEG", quality=92)
        return output.getvalue()
