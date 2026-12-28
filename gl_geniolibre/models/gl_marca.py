# -*- coding: utf-8 -*-
"""Marca del cliente y vistas previas de las propuestas, copiando y pegando con la IA del equipo."""
from io import BytesIO

from PIL import Image

from odoo import api, fields, models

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
            image = pub.vista_previa_ids[:1]
            pub.vista_previa_url = f"/web/image/{image.id}" if image else False

    def _pasar_vista_previa(self, task):
        """Copia la muestra a los adjuntos de la tarea, en JPG: es lo que aceptan la tarea e Instagram.
        No toca una tarea que ya tiene archivos o está aprobada."""
        self.ensure_one()
        if not self.vista_previa_ids or task.adjuntos_ids or task.state == "03_approved":
            return
        files = []
        for attachment in self.vista_previa_ids.sorted("id"):
            try:
                with Image.open(BytesIO(attachment.raw or b"")) as source:
                    image = source.convert("RGBA")
            except (OSError, ValueError):
                continue  # No es una imagen: queda solo en la propuesta.
            page = Image.new("RGB", image.size, "white")
            page.paste(image, mask=image.getchannel("A"))
            output = BytesIO()
            page.save(output, "JPEG", quality=92)
            files.append({
                "name": f"vista_previa_{len(files) + 1}.jpg", "raw": output.getvalue(),
                "mimetype": "image/jpeg", "res_model": "project.task", "res_id": task.id})
        if files:
            task.adjuntos_ids = self.env["ir.attachment"].create(files)
