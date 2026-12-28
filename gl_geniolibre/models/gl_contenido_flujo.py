import json
import re
import time

import requests
import pytz
from odoo import models, fields, api
from odoo.exceptions import ValidationError
from datetime import datetime
from datetime import timedelta

from ..services.social_http import response_error_message, sanitize_error_message
from .gl_social_ai import AI_DAYS, AI_ORIGIN
from .gl_social_metrics import NETWORKS

# Odoo corta cada petición a los 120 segundos: la consulta y su reintento caben antes.
AI_SECONDS = 110
AI_RETRY_SECONDS = 30
INSTRUCTIONS_ROLE = (
    "Eres un analista de reuniones experto en extraer requisitos y convertirlos en "
    "instrucciones precisas para producción de contenido. Respondes solo texto plano "
    "con el formato solicitado."
)
HOLIDAYS_ROLE = (
    "Eres un asistente de marketing experto en planificación de contenidos y efemérides. "
    "Responde de forma breve y estructurada."
)


# Lo que recibe quien diseña, graba o usa una IA de imagen o video.
MATERIAL_RULES = """MATERIAL (va en `recomendaciones`)
Es el encargo para quien diseña, graba o usa una IA generativa. Un solo texto, con saltos de línea. Sé concreto: nada de «imagen llamativa» o «estilo moderno».
- Post o story: «Escena:» quién, qué hace y dónde. «Encuadre y luz:». «Composición:» dónde va la foto y dónde el texto.
- Carrusel: «Estilo:» común a todas y luego una línea por lámina, «Lámina 1: escena». De 3 a 6 láminas.
- Reel: «Portada: escena vertical». «Siempre igual:» personaje, ropa y lugar, bien descritos, porque cada toma se genera por separado. Luego de 3 a 5 tomas que sigan el guion, una por línea y de 4, 6 u 8 segundos: «Toma 1 (8 s): qué se ve, movimiento de cámara, sonido y la frase que se dice». Al final «Audio:» y la duración total.
- Escenas que el cliente pueda fotografiar o grabar. No inventes resultados, personas reales ni instalaciones. No repitas la misma escena entre publicaciones ni describas logos.

"""


def plain_text(value):
    """Láminas o tomas que la IA manda como lista u objeto, una por línea."""
    if isinstance(value, dict):
        parts = [(f"{key}: ", item) for key, item in value.items()]
    elif isinstance(value, list):
        parts = [("", item) for item in value]
    else:
        return "" if value is None else str(value).strip()
    lines = []
    for label, item in parts:
        text = plain_text(item)
        if text:
            lines.append(label.rstrip() + "\n" + text if label and "\n" in text else label + text)
    return "\n".join(lines)


def titulo_sin_numero(title):
    """«Post 01 (Carrusel) - Rosas» → «Rosas»."""
    title = (title or "").strip()
    return re.sub(r"^(Post|Reel|Story|Historia)\s+\d+(?:\s+\(Carrusel\))?\s*-\s*", "", title,
                  flags=re.IGNORECASE) or "Sin título"


class GeneradorContenidoPropuesta(models.Model):
    _name = "gl.contenido.propuesta"
    _description = "Publicación generada desde IA"
    _rec_name = "titulo"
    _order = "fecha_publicacion asc, id asc"

    mostrar_chatter = fields.Boolean(related="flujo_id.mostrar_chatter")
    flujo_id = fields.Many2one("gl.contenido.flujo", string="Flujo Relacionado", ondelete="cascade")

    titulo = fields.Char("Título", required=True)
    fecha_publicacion = fields.Datetime("Fecha y Hora de Publicación")
    tipo = fields.Selection([
        ("post", "Post"),
        ("reel", "Reel"),
        ("story", "Story"),
        ("carrusel", "Carrusel"),
    ], string="Tipo de Contenido", default="post")
    descripcion = fields.Text("Descripción")
    texto_en_diseno = fields.Text("Texto en Diseño")
    copy = fields.Text("Copy del Post")
    hashtags = fields.Text("Hashtags")
    recomendaciones = fields.Text("Recomendaciones de Diseño")
    cambios = fields.Text("Modificaciones")
    aprobado = fields.Boolean("Aprobado", default=False)
    es_historia = fields.Boolean("Es Historia", default=False)
    tarea_id = fields.Many2one("project.task", string="Tarea", readonly=True, copy=False)
    tarea_historia_id = fields.Many2one("project.task", string="Tarea de historia", readonly=True, copy=False)


class GeneradorContenidoFlujo(models.Model):
    _name = "gl.contenido.flujo"
    name = fields.Char(string="Nombre del Flujo", required=True, tracking=True, help="Nombre o título principal del flujo de contenido (ej. Campaña de Julio, Newport - Cursos de Manejo)")

    _description = "Flujo del Generador de Contenido"
    _inherit = [
        "mail.thread",
        "mail.activity.mixin"
    ]
    fecha_presentacion = fields.Datetime(string="Fecha de Presentación", tracking=True, help="Fecha en la que se presenta o entrega el flujo de contenido")

    date_start = fields.Date(string="Fecha de Inicio", tracking=True, help="Fecha de inicio del rango de planificación o análisis.")
    date = fields.Date(string="Fecha de Fin", tracking=True, help="Fecha de fin del rango de planificación o análisis.")
    plan_cliente = fields.Char(string="Plan del Cliente", related="project_id.plan_descripcion", readonly=True)
    plan_post = fields.Integer(string="Posts", related="project_id.plan_post", readonly=True)
    plan_historia = fields.Integer(string="Historias", related="project_id.plan_historia", readonly=True)
    plan_reel = fields.Integer(string="Reels", related="project_id.plan_reel", readonly=True)
    redes_ids = fields.Many2many("red.social", string="Redes Sociales Activas")
    partner_id = fields.Many2one("res.partner", string="Cliente", required=True, tracking=True)
    industria = fields.Char("Industria del Cliente")
    etapa = fields.Selection([
        ("ideas", "Creación de Ideas"),
        ("reunion", "Reunión con Cliente"),
        ("refinar", "Refinamiento"),
        ("publicaciones", "Publicaciones Listas"),
    ], string="Etapa", default="ideas", group_expand="_expand_etapas")

    # Etapa: Ideas
    notas = fields.Text("Notas")
    nivel_contenido = fields.Selection(selection=[
        ("minimalista", "Minimalista"),
        ("balanceado", "Balanceado"),
        ("detallado", "Detallado"),
    ], string="Cantidad de contenido", default="balanceado", required=True, )
    usar = fields.Text("Usar")
    evitar = fields.Text("Evitar")
    promtp_ideas = fields.Text("Promtp para Chatpgt")
    promtp_respuesta = fields.Text("Respuesta de Chatpgt")
    ideas_generadas = fields.Html("Ideas Generadas")
    orientacion_comunicacion = fields.Selection([
        ("formativa", "Formativa / Educativa"),
        ("informativa", "Informativa / Profesional"),
        ("emocional", "Emocional / Inspiracional"),
        ("comercial", "Comercial / Persuasiva"),
        ("aspiracional", "Aspiracional / Motivacional"),
        ("relacional", "Relacional / Cercana con la comunidad"),
    ], string="Orientación de la Comunicación", help="Define el enfoque principal del tono con la comunidad o clientes durante esta campaña o mes.")
    tono_comunicacion = fields.Selection([
        ("alegre", "Alegre"),
        ("juvenil", "Juvenil"),
        ("corporativo", "Corporativo"),
        ("empatico", "Empático"),
        ("profesional", "Profesional"),
        ("aspiracional", "Aspiracional"),
    ], string="Tono de Comunicación", help="Define el estilo expresivo o personalidad con la que se comunica la marca en esta campaña.")
    marketing_research_id = fields.Many2one(
        "gl.marketing.intelligence", string="Investigación de Marketing",
        domain="[('partner_id','=',partner_id),('state','=','approved')]",
        help="Informe aprobado que alimenta las ideas y los copies.",
    )
    competencia_urls = fields.Text(string="Competencia (URLs)", help="Lista de URLs o referencias de la competencia que pueden servir como inspiración o benchmark.")
    tendencias_urls = fields.Text(string="Tendencias (URLs)", help="Enlaces a videos, imágenes o publicaciones en tendencia relacionadas con la industria.")
    publico_objetivo = fields.Text(string="Público Objetivo", help="Describe el público meta de la campaña: edad, ubicación, intereses, nivel socioeconómico, etc.")
    dias_festivos_referencia = fields.Text(string="Días Festivos / Eventos Relevantes", help="Días festivos o eventos clave sugeridos por IA en función de la industria o temporada.")
    publicacion_ids = fields.One2many("gl.contenido.propuesta", "flujo_id", string="Ideas / Publicaciones")

    # Etapa: Reunión
    feedback_cliente = fields.Text("Feedback del Cliente")
    anotaciones_cliente = fields.Text("Anotaciones de la Reunión")
    promtp_refinamiento = fields.Text("Promtp de Refinamiento")
    promtp_respuesta_refinamiento = fields.Text("Respuesta de Refinamiento")

    # Etapa: Refinamiento
    plan_base = fields.Html("Plan Base")
    plan_refinado = fields.Html("Plan Refinado")

    # Etapa: Publicaciones
    project_id = fields.Many2one("project.project", string="Proyecto Relacionado", domain="[('partner_id', '=', partner_id), ('project_type','=','marketing')]", tracking=True, )
    user_ids = fields.Many2many("res.users", string="Responsables")

    metricas = fields.Text("Métricas (JSON)")

    copiar_prompts = fields.Boolean(compute="_compute_screen_settings")
    mostrar_chatter = fields.Boolean(compute="_compute_screen_settings")
    ideas_bloqueadas = fields.Boolean(compute="_compute_avance")
    avance = fields.Char("Avance", compute="_compute_avance")
    # Respuestas de texto simple: se pegan directo en su campo, sin paso de aplicar.
    prompt_festivos = fields.Text(compute="_compute_prompt_festivos")
    prompt_instrucciones = fields.Text(compute="_compute_prompt_instrucciones")

    @api.depends("industria", "date_start", "date", "partner_id")
    def _compute_prompt_festivos(self):
        for rec in self:
            ready = rec.industria and rec.date_start and rec.date
            rec.prompt_festivos = ready and f"{HOLIDAYS_ROLE}\n\n{rec._holidays_prompt()}"

    @api.depends("feedback_cliente", "partner_id")
    def _compute_prompt_instrucciones(self):
        for rec in self:
            ready = (rec.feedback_cliente or "").strip()
            rec.prompt_instrucciones = ready and f"{INSTRUCTIONS_ROLE}\n\n{rec._instructions_prompt()}"

    def _compute_screen_settings(self):
        params = self.env["ir.config_parameter"].sudo()
        self.copiar_prompts = params.get_bool("chatgpt.copiar_prompts")
        self.mostrar_chatter = params.get_bool("gl_marketing.mostrar_chatter")

    @api.depends("publicacion_ids.aprobado", "publicacion_ids.es_historia", "plan_historia",
                 "publicacion_ids.tarea_id", "publicacion_ids.tarea_historia_id")
    def _compute_avance(self):
        for rec in self:
            pubs = rec.publicacion_ids
            rec.ideas_bloqueadas = any(p.aprobado or p.tarea_id or p.tarea_historia_id for p in pubs)
            rec.avance = "Aprobadas: %d de %d · Historias: %d de %d" % (
                len(pubs.filtered("aprobado")), len(pubs),
                len(pubs.filtered("es_historia")), rec.plan_historia)

    _CONTENT_TYPE_ALIASES = {
        "post": "post",
        "feed": "post",
        "reel": "reel",
        "video_reels": "reel",
        "story": "story",
        "historia": "story",
        "video_stories": "story",
        "carrusel": "carrusel",
        "carousel": "carrusel",
    }

    @api.model
    def _ask_ai(self, apply, *, prompt, system_prompt):
        """Consulta a la IA y aplica su respuesta con `apply(texto)`. Si la respuesta no
        sirve, se la devuelve una vez con el motivo para que la corrija."""
        deadline = time.monotonic() + AI_SECONDS
        question = prompt
        while True:
            answer = self._call_openai_chat_completion(
                prompt=question, system_prompt=system_prompt, timeout=deadline - time.monotonic())
            try:
                with self.env.cr.savepoint():
                    return apply(answer)
            except ValidationError as exc:
                if question != prompt or deadline - time.monotonic() < AI_RETRY_SECONDS:
                    raise ValidationError(
                        f"La IA respondió algo que no se puede usar: {exc}\nVuelve a intentarlo.") from exc
                question = (
                    f"{prompt}\n\nTu respuesta anterior fue:\n{answer}\n\nNo sirve por este motivo: {exc}\n"
                    "Corrígela y devuelve la respuesta completa, solo el JSON.")

    def action_generar_directo_ia(self):
        for rec in self:
            if rec.etapa != "ideas":
                raise ValidationError("Las ideas se generan en la etapa Creación de Ideas.")
            # Todo lo que puede fallar se revisa antes de pagar la consulta.
            rec._check_plan()
            rec._check_replaceable_ideas()
            rec.generate_prompt()

            def apply(answer, rec=rec):
                rec.promtp_respuesta = answer
                rec.crear_ideas()

            rec._ask_ai(
                apply, prompt=rec.promtp_ideas,
                system_prompt="Eres estratega de marketing. Responde SOLO con el arreglo JSON pedido, sin markdown.")
        return {"type": "ir.actions.client", "tag": "reload"}

    def action_preparar_prompt(self):
        """Modo copiar y pegar: revisa lo mismo que la consulta directa antes de armar el prompt."""
        for rec in self:
            rec._check_plan()
        return self.generate_prompt()

    def _check_replaceable_ideas(self):
        """Lo avanzado solo se reemplaza desde los botones que antes piden confirmación."""
        self.ensure_one()
        if self.env.context.get("reemplazar_avance"):
            return
        con_tarea = self.publicacion_ids.filtered(lambda p: p.tarea_id or p.tarea_historia_id)
        if con_tarea:
            raise ValidationError(
                f"Este plan ya tiene {len(con_tarea)} propuestas con tarea creada: crear de nuevo las borraría.\n"
                "Para otras ideas, crea un plan nuevo.")
        aprobadas = self.publicacion_ids.filtered("aprobado")
        if aprobadas:
            raise ValidationError(
                f"Este plan ya tiene {len(aprobadas)} propuestas aprobadas: crear de nuevo las borraría.\n"
                "Para reemplazarlas, quítales la aprobación. Para otras ideas, crea un plan nuevo.")

    def action_ir_a_propuestas(self):
        """Quien vuelve a Ideas con propuestas hechas necesita cómo regresar sin crear otras."""
        for record in self:
            if record.etapa == "ideas" and record.publicacion_ids:
                record.etapa = "reunion"
        return True

    def _check_plan(self):
        self.ensure_one()
        if not self.project_id:
            raise ValidationError("Selecciona el Proyecto: de ahí sale cuántos posts y reels pedir.")
        if not self.plan_post and not self.plan_reel:
            raise ValidationError("El plan del proyecto tiene 0 posts y 0 reels. Complétalo en el proyecto.")

    # ------------------------------------------------------------------
    # Métricas Sociales
    # ------------------------------------------------------------------
    def _metrics_period(self):
        """Los 90 días anteriores al plan (o los últimos cerrados, si el plan es futuro)."""
        self.ensure_one()
        end = self.date_start - timedelta(days=1) if self.date_start else False
        return self.env["gl.social.daily"]._ai_period(False, end)

    def _metrics_networks(self):
        known = {label.lower(): key for key, label in NETWORKS}
        chosen = [known[name] for name in (red.name.strip().lower() for red in self.redes_ids) if name in known]
        return chosen or None

    def _fill_metrics(self):
        """Pone en `metricas` lo guardado en Métricas Sociales. Devuelve si había datos.
        Sin datos solo borra lo automático: lo escrito a mano en planes viejos se conserva."""
        self.ensure_one()
        data = self.env["gl.social.daily"]._ai_context(
            self.partner_id, *self._metrics_period(), self._metrics_networks())
        if data:
            self.metricas = json.dumps(data, ensure_ascii=False, indent=2)
        elif f'"origen": "{AI_ORIGIN}"' in (self.metricas or ""):
            self.metricas = False
        return bool(data)

    def _metrics_for_prompt(self):
        """Se rehace siempre, para no usar números de otro cliente o de otras fechas."""
        self.ensure_one()
        self._fill_metrics()
        text = (self.metricas or "").strip()
        try:
            return json.loads(text) if text else {}
        except ValueError:
            return {"texto": text}

    def action_cargar_metricas(self):
        self.ensure_one()
        if not self.partner_id:
            raise ValidationError("Selecciona primero el cliente.")
        notes = self.env["gl.social.daily"]._ai_sync(
            self.partner_id, *self._metrics_period(), self._metrics_networks())
        found = self._fill_metrics()
        start, end = self._metrics_period()
        message = (f"Métricas del {start:%d/%m/%Y} al {end:%d/%m/%Y} cargadas." if found
                   else "El cliente no tiene métricas guardadas ni redes conectadas con datos.")
        return {
            "type": "ir.actions.client", "tag": "display_notification",
            "params": {
                "title": "Métricas Sociales", "message": "\n".join([message, *notes]),
                "type": "success" if found and not notes else "warning", "sticky": bool(notes),
                "next": {"type": "ir.actions.client", "tag": "reload"},
            },
        }

    @api.onchange("partner_id", "project_id")
    def _onchange_marketing_research(self):
        """Propone la última investigación aprobada del cliente y suelta la de otro."""
        for record in self:
            research = record.marketing_research_id
            if research and (research.partner_id != record.partner_id
                             or research.project_id and research.project_id != record.project_id):
                record.marketing_research_id = research = False
            if not research and record.partner_id:
                record.marketing_research_id = self.env["gl.marketing.intelligence"].search([
                    ("partner_id", "=", record.partner_id.id), ("state", "=", "approved"),
                    ("project_id", "in", [False, *record.project_id.ids]),
                ], order="analyzed_at desc, id desc", limit=1)

    def action_refinar_directo_ia(self):
        for rec in self:
            if rec.etapa != "reunion":
                raise ValidationError("El refinamiento se ejecuta en la etapa reunión.")
            rec.generate_prompt_reunion()

            def apply(answer, rec=rec):
                rec.promtp_respuesta_refinamiento = answer
                rec.aceptar_refinamiento()

            rec._ask_ai(
                apply, prompt=rec.promtp_refinamiento,
                system_prompt="Eres editor de contenido. Devuelve solamente un arreglo JSON válido y conserva "
                              "todos los IDs indicados.")
        return {"type": "ir.actions.client", "tag": "reload"}

    @api.constrains("marketing_research_id", "partner_id", "project_id")
    def _check_marketing_research(self):
        for record in self:
            research = record.marketing_research_id
            if research and research.partner_id != record.partner_id:
                raise ValidationError("La investigación no pertenece al cliente del flujo.")
            if research and research.project_id and research.project_id != record.project_id:
                raise ValidationError("La investigación pertenece a otro proyecto.")

    def action_open_marketing_research(self):
        self.ensure_one()
        # La investigación mira hacia atrás: no sirve el período futuro del plan.
        start, end = self._metrics_period()
        return {
            "type": "ir.actions.act_window",
            "name": "Inteligencia de Marketing",
            "res_model": "gl.marketing.intelligence",
            "view_mode": "list,form",
            "domain": [("partner_id", "=", self.partner_id.id)],
            "context": {
                "default_partner_id": self.partner_id.id,
                "default_project_id": self.project_id.id or False,
                "default_industry": self.industria or "",
                "default_audience": self.publico_objetivo or "",
                "default_date_start": start,
                "default_date_end": end,
            },
        }

    def ver_calendario(self):
        """Abre las propuestas del flujo actual en vista calendario"""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": "Calendario de Propuestas",
            "res_model": "gl.contenido.propuesta",
            "view_mode": "calendar,form",
            "domain": [
                ("flujo_id", "=", self.id)
            ],
            "context": {
                "default_flujo_id": self.id,
            },
            "target": "current",
        }

    def _expand_etapas(self, values, domain):
        return [
            "ideas",
            "reunion",
            "refinar",
            "publicaciones"
        ]

    @api.constrains("date_start", "date")
    def _check_date_range(self):
        for record in self:
            if record.date_start and record.date and record.date_start > record.date:
                raise ValidationError("La fecha de inicio no puede ser mayor que la fecha final.")

    @api.constrains("project_id", "partner_id")
    def _check_project_partner_consistency(self):
        for record in self:
            if not record.project_id:
                continue
            if record.project_id.partner_id and record.partner_id and record.project_id.partner_id != record.partner_id:
                raise ValidationError("El proyecto seleccionado no pertenece al mismo cliente del flujo.")
            if getattr(record.project_id, "project_type", False) and record.project_id.project_type != "marketing":
                raise ValidationError("El proyecto relacionado del flujo debe ser de tipo marketing.")

    def _get_openai_client_config(self):
        icp = self.env["ir.config_parameter"].sudo()
        api_key = icp.get_str("chatgpt.api_key")
        base_url = icp.get_str("chatgpt.base_url", "https://api.openai.com/v1")
        model = icp.get_str("chatgpt.model", "gpt-4.1-mini")

        if not api_key:
            raise ValidationError("Falta la API Key de la IA. Ponla en Ajustes → GenioLibre → ChatGPT / OpenAI.")

        return api_key, base_url.rstrip("/"), model

    def _call_openai_chat_completion(self, *, prompt, system_prompt, temperature=0.2, timeout=60):
        api_key, base_url, model = self._get_openai_client_config()
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            "temperature": temperature,
        }

        try:
            response = requests.post(
                f"{base_url}/chat/completions", headers=headers, json=payload, timeout=timeout)
            if response.status_code == 400 and "temperature" in response.text:
                # Los modelos de razonamiento solo aceptan su temperatura por defecto.
                payload.pop("temperature")
                response = requests.post(
                    f"{base_url}/chat/completions", headers=headers, json=payload, timeout=timeout)
            if response.status_code != 200:
                raise ValidationError(
                    f"La IA rechazó la consulta (código {response.status_code}): {response_error_message(response)}")
            choice = response.json()["choices"][0]
            raw = (choice["message"].get("content") or "").strip()
        except requests.exceptions.Timeout as e:
            raise ValidationError(
                "La IA tardó demasiado. Vuelve a intentarlo, o usa un período más corto o menos contenido.") from e
        except (requests.exceptions.RequestException, ValueError, TypeError, KeyError, IndexError, AttributeError) as e:
            raise ValidationError(f"Error al consultar la IA: {sanitize_error_message(e)}") from e

        if choice.get("finish_reason") == "length":
            raise ValidationError("La respuesta de la IA llegó cortada. Usa un período más corto o menos contenido.")
        if not raw:
            raise ValidationError("La IA no devolvió contenido.")

        return raw

    def _normalize_content_type(self, tipo, *, field_name="tipo"):
        tipo_raw = (tipo or "").strip().lower()
        normalized = self._CONTENT_TYPE_ALIASES.get(tipo_raw)
        if not normalized:
            raise ValidationError(
                f"Tipo de contenido inválido en '{field_name}': {tipo!r}. "
                "Usa uno de: post, reel, story, carrusel."
            )
        return normalized

    def _parse_json_list_field(self, raw_value, *, field_name):
        if not (raw_value or "").strip():
            raise ValidationError("Primero pega la respuesta de la IA en la casilla.")

        raw_value = raw_value.strip()
        if raw_value.startswith("```"):
            raw_value = raw_value.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        try:
            # strict=False: acepta saltos de línea sueltos dentro de los textos.
            data = json.loads(raw_value, strict=False)
        except json.JSONDecodeError as e:
            raise ValidationError(f"El campo '{field_name}' no contiene un JSON válido:\n{e}")

        if isinstance(data, dict):
            # Algunos modelos envuelven la lista: {"publicaciones": [...]}.
            lists = [value for value in data.values() if isinstance(value, list)]
            data = lists[0] if len(lists) == 1 else data
        if not isinstance(data, list):
            raise ValidationError(f"El campo '{field_name}' debe contener una lista JSON de objetos.")

        for item in data:
            for key in ("texto_en_diseno", "recomendaciones"):
                if isinstance(item, dict) and isinstance(item.get(key), (list, dict)):
                    item[key] = plain_text(item[key])
        return data

    def _normalize_hashtags(self, hashtags):
        if not hashtags:
            return ""
        if isinstance(hashtags, list):
            cleaned = []
            seen = set()
            for hashtag in hashtags:
                tag = str(hashtag or "").strip()
                if not tag:
                    continue
                if not tag.startswith("#"):
                    tag = f"#{tag}"
                tag = tag.lower()
                if tag not in seen:
                    seen.add(tag)
                    cleaned.append(tag)
            return " ".join(cleaned)

        if isinstance(hashtags, str):
            parts = hashtags.replace(",", " ").split()
            return self._normalize_hashtags(parts)

        raise ValidationError("El campo 'hashtags' debe ser una lista o un texto.")

    def _validate_publication_date_in_range(self, record, fecha_publicacion, *, item_index):
        if not fecha_publicacion or not record.date_start or not record.date:
            return

        fecha_local = fields.Datetime.context_timestamp(record, fecha_publicacion)
        fecha_local_date = fecha_local.date()
        if fecha_local_date < record.date_start or fecha_local_date > record.date:
            raise ValidationError(
                f"La publicación #{item_index} tiene fecha {fecha_local.strftime('%Y-%m-%d %H:%M:%S')} "
                f"fuera del rango del flujo ({record.date_start} a {record.date})."
            )

    def _parse_publicacion_payload(self, record, item, *, item_index, tz):
        if not isinstance(item, dict):
            raise ValidationError(f"El elemento #{item_index} del JSON debe ser un objeto.")

        titulo_base = (item.get("titulo") or "").strip()
        if not titulo_base:
            raise ValidationError(f"La publicación #{item_index} no tiene 'titulo'.")

        tipo = self._normalize_content_type(item.get("tipo") or "post", field_name=f"tipo[{item_index}]")

        fecha_publicacion_str = (item.get("fecha_publicacion") or "").strip()
        if not fecha_publicacion_str:
            raise ValidationError(f"La publicación '{titulo_base}' no tiene 'fecha_publicacion'.")

        if len(fecha_publicacion_str) == 10:
            fecha_publicacion_str = f"{fecha_publicacion_str} 08:00:00"

        try:
            fecha_local = datetime.strptime(fecha_publicacion_str, "%Y-%m-%d %H:%M:%S")
            fecha_local = tz.localize(fecha_local)
            fecha_utc = fecha_local.astimezone(pytz.UTC)
            fecha_publicacion = fecha_utc.replace(tzinfo=None)
        except (ValueError, TypeError, pytz.AmbiguousTimeError, pytz.NonExistentTimeError):
            raise ValidationError(
                f"Formato de fecha inválido en la publicación #{item_index}: {fecha_publicacion_str}. "
                "Usa 'YYYY-MM-DD HH:MM:SS'."
            )

        self._validate_publication_date_in_range(record, fecha_publicacion, item_index=item_index)

        for text_field in ("descripcion", "texto_en_diseno", "copy", "recomendaciones"):
            value = item.get(text_field)
            if value is not None and not isinstance(value, str):
                raise ValidationError(
                    f"El campo '{text_field}' de la publicación #{item_index} debe ser texto."
                )

        return {
            "titulo_base": titulo_base,
            "tipo": tipo,
            "fecha_publicacion": fecha_publicacion,
            "descripcion": item.get("descripcion"),
            "texto_en_diseno": item.get("texto_en_diseno"),
            "copy": item.get("copy"),
            "hashtags": self._normalize_hashtags(item.get("hashtags")),
            "recomendaciones": item.get("recomendaciones"),
        }

    def _validate_plan_counts(self, record, publicaciones):
        counts = {
            "post": sum(1 for item in publicaciones if item["tipo"] in ("post", "carrusel")),
            "reel": sum(1 for item in publicaciones if item["tipo"] == "reel"),
        }
        expected = {
            "post": int(record.plan_post or 0),
            "reel": int(record.plan_reel or 0),
        }

        mismatches = []
        for tipo, expected_count in expected.items():
            if counts[tipo] != expected_count:
                mismatches.append(f"{tipo}: esperado {expected_count}, recibido {counts[tipo]}")

        if mismatches:
            raise ValidationError(
                "La respuesta JSON no coincide con el plan del cliente. "
                + " | ".join(mismatches)
            )

    def _validate_story_selection(self, record):
        expected = int(record.plan_historia or 0)
        selected = len(record.publicacion_ids.filtered(lambda p: p.es_historia))
        if selected != expected:
            raise ValidationError(
                f"Debes seleccionar exactamente {expected} publicaciones como historias en Refinamiento. "
                f"Actualmente hay {selected} seleccionadas."
            )

    def _instructions_prompt(self):
        self.ensure_one()
        partner = self.partner_id
        idioma = (partner.lang or "es_ES").split("_")[0]
        pais = partner.country_id.name or "Perú"
        ciudad = partner.city or "Lima"

        prompt = (
            "Analiza la transcripción de la reunión del cliente y conviértela en instrucciones claras, "
            "exhaustivas y accionables para el equipo de contenido. No omitas ningún pedido, cambio, "
            "restricción, preferencia, tono, formato, fechas o entregables.\n\n"
            f"Idioma objetivo: {idioma}\n"
            f"Ubicación: {ciudad}, {pais}\n\n"
            "Devuelve SOLO texto plano con el siguiente formato exacto:\n"
            "INSTRUCCIONES\n"
            "- [tipo] instrucción...\n"
            "\n"
            "PENDIENTES\n"
            "- pendiente...\n"
            "\n"
            "DUDAS\n"
            "- duda...\n\n"
            "Reglas:\n"
            "- Cada instrucción debe ser una sola acción clara.\n"
            "- Usa [tipo] como: cambio, nuevo, mantener, restriccion.\n"
            "- Si algo no está claro, va en DUDAS.\n"
            "- Si falta información o se requiere confirmación, va en PENDIENTES.\n"
            "- No inventes datos.\n\n"
            f"Transcripción:\n{self.feedback_cliente.strip()}"
        )
        return prompt

    def convertir_a_instrucciones(self):
        for record in self:
            feedback = (record.feedback_cliente or "").strip()
            if not feedback:
                raise ValidationError("No hay feedback del cliente para analizar.")

            record.anotaciones_cliente = self._call_openai_chat_completion(
                prompt=record._instructions_prompt(),
                system_prompt=INSTRUCTIONS_ROLE,
                temperature=0.2,
                timeout=60,
            )

        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Instrucciones generadas",
                "message": "Se generaron instrucciones desde la transcripción del cliente.",
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "reload"},
            },
        }

    def crear_ideas(self):

        for record in self:
            record._check_plan()
            record._check_replaceable_ideas()
            user_tz_name = self.env.user.tz or "UTC"
            try:
                tz = pytz.timezone(user_tz_name)
            except pytz.UnknownTimeZoneError:
                tz = pytz.UTC

            data = self._parse_json_list_field(record.promtp_respuesta, field_name="promtp_respuesta")

            publicaciones_preparadas = []
            for item_index, item in enumerate(data, start=1):
                publicaciones_preparadas.append(
                    self._parse_publicacion_payload(record, item, item_index=item_index, tz=tz)
                )

            self._validate_plan_counts(record, publicaciones_preparadas)

            record.publicacion_ids.unlink()

            contadores = {
                "post": 0,
                "reel": 0,
                "story": 0,
            }

            for item in publicaciones_preparadas:
                tipo = item["tipo"]
                contador_key = "post" if tipo == "carrusel" else tipo
                contadores[contador_key] += 1
                numero = f"{contadores[contador_key]:02d}"

                titulo_base = item["titulo_base"]

                if tipo == "carrusel":
                    titulo_final = f"Post {numero} (Carrusel) - {titulo_base}"
                else:
                    titulo_final = f"{tipo.capitalize()} {numero} - {titulo_base}"

                vals = {
                    "flujo_id": record.id,
                    "titulo": titulo_final,
                    "fecha_publicacion": item["fecha_publicacion"],
                    "tipo": tipo,
                    "descripcion": item["descripcion"],
                    "texto_en_diseno": item["texto_en_diseno"],
                    "copy": item["copy"],
                    "hashtags": item["hashtags"],
                    "recomendaciones": item["recomendaciones"],
                    "aprobado": False,
                    "es_historia": False,
                }

                self.env["gl.contenido.propuesta"].create(vals)

            record.etapa = "reunion"

        return {
            "effect": {
                "fadeout": "slow",
                "message": "✅ Propuestas creadas correctamente y numeradas por tipo.",
                "type": "rainbow_man",
            }
        }

    def etapa_perfeccionamiento(self):
        # --- Cambiar la etapa del flujo ---
        for record in self:
            record.etapa = "refinar"
        return {
            "effect": {
                "fadeout": "slow",
                "message": "✅ Flujo movido a refinamiento.",
                "type": "rainbow_man",
            }
        }

    def aceptar_refinamiento(self):

        for record in self:
            data = self._parse_json_list_field(
                record.promtp_respuesta_refinamiento,
                field_name="promtp_respuesta_refinamiento",
            )

            if not record.publicacion_ids:
                raise ValidationError("No hay publicaciones asociadas a este flujo.")

            publicaciones_actuales = {pub.id: pub for pub in record.publicacion_ids}
            publicaciones_reemplazo = []
            ids_recibidos = set()

            for item_index, item in enumerate(data, start=1):
                if not isinstance(item, dict):
                    raise ValidationError(f"El elemento #{item_index} del refinamiento debe ser un objeto.")

                pub_id = item.get("id")
                if not pub_id:
                    raise ValidationError(f"La entrada #{item_index} del refinamiento no contiene el campo 'id'.")

                publicacion = publicaciones_actuales.get(pub_id)
                if not publicacion:
                    raise ValidationError(f"No se encontró la publicación con ID {pub_id} dentro de este flujo.")
                if publicacion.aprobado:
                    raise ValidationError(f"No se puede modificar una publicación aprobada: {pub_id}.")
                if pub_id in ids_recibidos:
                    raise ValidationError(f"ID de refinamiento duplicado: {pub_id}.")
                ids_recibidos.add(pub_id)

                titulo = item.get("titulo", publicacion.titulo)
                if titulo is not None and not isinstance(titulo, str):
                    raise ValidationError(f"El campo 'titulo' en el refinamiento #{item_index} debe ser texto.")
                titulo = (titulo or "").strip()
                if not titulo:
                    raise ValidationError(f"La publicación refinada #{item_index} no tiene 'titulo'.")

                tipo = self._normalize_content_type(
                    item.get("tipo", publicacion.tipo),
                    field_name=f"tipo[{item_index}]",
                )

                valores_reemplazo = {
                    "flujo_id": record.id,
                    "titulo": titulo,
                    "fecha_publicacion": publicacion.fecha_publicacion,
                    "tipo": tipo,
                    "descripcion": item.get("descripcion", publicacion.descripcion),
                    "texto_en_diseno": item.get("texto_en_diseno", publicacion.texto_en_diseno),
                    "copy": item.get("copy", publicacion.copy),
                    "hashtags": self._normalize_hashtags(item.get("hashtags", publicacion.hashtags)),
                    "recomendaciones": item.get("recomendaciones", publicacion.recomendaciones),
                    "cambios": publicacion.cambios,
                    "aprobado": publicacion.aprobado,
                    "es_historia": publicacion.es_historia,
                }

                for text_field in ("descripcion", "texto_en_diseno", "copy", "recomendaciones"):
                    value = valores_reemplazo[text_field]
                    if value and not isinstance(value, str):
                        raise ValidationError(
                            f"El campo '{text_field}' en el refinamiento #{item_index} debe ser texto."
                        )

                publicaciones_reemplazo.append((publicacion, valores_reemplazo))

            pendientes_ids = set(record.publicacion_ids.filtered(lambda p: not p.aprobado).ids)
            if ids_recibidos != pendientes_ids:
                raise ValidationError(
                    "La respuesta IA debe incluir exactamente las publicaciones no aprobadas."
                )

            for publicacion, vals in publicaciones_reemplazo:
                publicacion.write(vals)

        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Cambios aplicados",
                "message": "Las publicaciones del flujo fueron reemplazadas con el contenido refinado de IA.",
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "reload"},
            },
        }

    @staticmethod
    def _prompt_section(title, values):
        """Una línea por dato. Lo vacío no se envía: no le dice nada a la IA."""
        lines = [f"- {label}: {str(value).strip()}" for label, value in values if str(value or "").strip()]
        return f"{title}\n" + "\n".join(lines) + "\n\n" if lines else ""

    def _prompt_client(self):
        self.ensure_one()
        partner = self.partner_id
        language = (partner.lang or "es_ES").split("_")[0]

        def label(name):
            return dict(self._fields[name]._description_selection(self.env)).get(self[name])

        return self._prompt_section("CLIENTE", [
            ("Nombre", partner.name), ("Industria", self.industria),
            ("Público objetivo", self.publico_objetivo),
            ("Orientación", label("orientacion_comunicacion")), ("Tono", label("tono_comunicacion")),
            ("Usar", self.usar), ("Evitar", self.evitar),
            ("Idioma", {"es": "español", "en": "inglés"}.get(language, language)),
            ("Ubicación", f"{partner.city or 'Lima'}, {partner.country_id.name or 'Perú'}"),
        ])

    def _prompt_brand(self):
        """Solo dirige las escenas; los colores y letras exactos los pone el prompt de imagen."""
        guia = (self.partner_id.guia_marca or "").strip()
        return f"MARCA (respétala en el material)\n{guia}\n\n" if guia else ""

    def generate_prompt_reunion(self):
        for record in self:
            publicaciones = record.publicacion_ids.filtered(lambda p: not p.aprobado)
            if not publicaciones:
                raise ValidationError("No hay publicaciones pendientes de refinamiento.")

            filas = []
            for pub in publicaciones:
                fila = {
                    "id": pub.id, "titulo": pub.titulo, "tipo": pub.tipo, "descripcion": pub.descripcion,
                    "texto_en_diseno": pub.texto_en_diseno, "copy": pub.copy,
                    "hashtags": (pub.hashtags or "").split(), "recomendaciones": pub.recomendaciones,
                    "cambios": pub.cambios,
                }
                filas.append(json.dumps(
                    {key: value.strip() if isinstance(value, str) else value for key, value in fila.items() if value},
                    ensure_ascii=False))

            record.promtp_refinamiento = (
                f"Eres especialista en marketing de {record.industria or 'la industria del cliente'}. "
                "Usa solo los datos de abajo; no inventes información.\n\n"
                + record._prompt_client()
                + record._prompt_section("REUNIÓN", [
                    ("Feedback del cliente", record.feedback_cliente),
                    ("Anotaciones", record.anotaciones_cliente),
                ])
                + record._prompt_brand()
                + "PUBLICACIONES A REFINAR (una por línea)\n" + "\n".join(filas) + "\n\n"
                "TAREA\n"
                "Refina solo esas publicaciones: mejora redacción, claridad y coherencia sin rehacer la idea.\n"
                "Orden de prioridad: 1) `cambios` de cada publicación, 2) Anotaciones, 3) Feedback del cliente.\n\n"
                "REGLAS\n"
                "- Mantén el `id`. Cambia el `tipo` solo si `cambios` lo pide.\n"
                "- Respeta todo lo indicado en CLIENTE.\n"
                "- `copy`: AIDA sin escribir los nombres de las etapas.\n"
                "- `texto_en_diseno`: texto visual de la pieza, no copy. En un carrusel, una línea por lámina.\n"
                "- Hashtags en minúsculas y sin duplicados.\n\n"
                + MATERIAL_RULES +
                "Responde SOLO este JSON, sin explicaciones:\n"
                '[{"id": 1, "titulo": "", "tipo": "post | reel | story | carrusel", "descripcion": "", '
                '"texto_en_diseno": "", "copy": "", "hashtags": ["#uno"], "recomendaciones": ""}]'
            )
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "✅ Refinamiento generado",
                "message": "Cópialo, pega la respuesta JSON de la IA y aplícala.",
                "sticky": True,
                "type": "success",
                # Refresca sin recargar la página: así no se pierde la pestaña abierta.
                "next": {"type": "ir.actions.act_window_close"},
            },
        }

    def generar_tareas(self):

        def _format_hashtags(hashtags):
            if not hashtags:
                return ""
            if isinstance(hashtags, list):
                return " ".join(h.strip() for h in hashtags if h)
            return str(hashtags).strip()

        def _build_task_name(prop, index_by_type):
            base_title = titulo_sin_numero(prop.titulo)
            tipo = (prop.tipo or "").strip().lower()

            if tipo == "reel":
                return f"Reel {index_by_type:02d} - {base_title}"
            if tipo == "carrusel":
                return f"Post {index_by_type:02d} (Carrusel) - {base_title}"
            if tipo == "story":
                return f"Historia {index_by_type:02d} - {base_title}"
            return f"Post {index_by_type:02d} - {base_title}"

        TIPO_MAP = {
            "post": "feed",
            "feed": "feed",
            "carrusel": "feed",
            "reel": "video_reels",
            "video_reels": "video_reels",
            "historia": "video_stories",
            "story": "video_stories",
            "video_stories": "video_stories",
        }

        for record in self:
            if not record.project_id:
                raise ValidationError("Debes seleccionar un Proyecto antes de generar tareas.")

            propuestas = record.publicacion_ids.sorted(
                key=lambda p: (
                    p.fecha_publicacion or fields.Datetime.now(),
                    p.id,
                )
            )
            if not propuestas:
                raise ValidationError("No hay propuestas/publicaciones para generar tareas.")

            self._validate_story_selection(record)

            no_aprobadas = propuestas.filtered(lambda p: not getattr(p, "aprobado", False))
            if no_aprobadas:
                raise ValidationError(
                    f"Hay {len(no_aprobadas)} publicaciones sin aprobar en el flujo '{record.name}'."
                )

            partner_id = record.partner_id.id if record.partner_id else False
            redes_ids = record.redes_ids.ids if getattr(record, "redes_ids", False) else []
            asignados_ids = record.user_ids.ids if getattr(record, "user_ids", False) else []

            Task = self.env["project.task"]

            def _existing_task(vals):
                # Planes anteriores no guardaban la tarea: se reconoce para no duplicarla.
                return Task.search([
                    ("project_id", "=", vals["project_id"]), ("name", "=", vals["name"]),
                    ("tipo", "=", vals["tipo"]), ("fecha_publicacion", "=", vals["fecha_publicacion"]),
                ], limit=1)

            primary_name_map = {}
            story_name_map = {}
            counters = {
                "post": 0,
                "reel": 0,
                "story": 0,
            }

            for prop in propuestas:
                tipo = (prop.tipo or "").strip().lower()
                counter_key = "reel" if tipo == "reel" else "story" if tipo == "story" else "post"
                counters[counter_key] += 1
                primary_name_map[prop.id] = _build_task_name(prop, counters[counter_key])

            story_props = propuestas.filtered(lambda p: p.es_historia)
            for index, story_prop in enumerate(story_props, start=1):
                story_name_map[story_prop.id] = f"Historia {index:02d} - {titulo_sin_numero(story_prop.titulo)}"

            for prop in propuestas:
                if not prop.fecha_publicacion:
                    raise ValidationError("Todas las publicaciones deben tener Fecha de Publicación.")

                tipo_src = (prop.tipo or "").strip().lower()
                tipo_task = TIPO_MAP.get(tipo_src, "otro")

                fecha_deadline = fields.Datetime.from_string(prop.fecha_publicacion)
                fecha_deadline = fecha_deadline - timedelta(days=1)
                fecha_deadline = fecha_deadline.replace(hour=12, minute=0, second=0, microsecond=0)

                hashtags_txt = _format_hashtags(prop.hashtags)

                description = (prop.copy or "").strip().replace("\n", "<br/>")
                # El diseñador trabaja desde la tarea: ahí debe ver también cómo es la imagen o el video.
                material = (prop.recomendaciones or "").strip()
                objetivo = "\n\n".join(filter(None, [
                    (prop.descripcion or "").strip(), material and f"MATERIAL\n{material}"]))
                vals = {
                    "name": primary_name_map[prop.id],
                    "project_id": record.project_id.id,
                    "user_ids": [
                        (6, 0, asignados_ids)
                    ],
                    "fecha_publicacion": prop.fecha_publicacion,
                    "date_deadline": fecha_deadline,
                    "tipo": tipo_task,
                    "red_social_ids": [
                        (6, 0, redes_ids)
                    ],
                    "partner_id": partner_id,
                    "post_estado": "Pendiente",
                    "texto_en_diseno": (prop.texto_en_diseno or "").strip(),
                    "hashtags": hashtags_txt,
                    "description": description,
                    "objetivo": objetivo,
                }

                if not prop.tarea_id:
                    prop.tarea_id = _existing_task(vals) or Task.create(vals)

                if prop.es_historia and not prop.tarea_historia_id:
                    historia_vals = dict(vals)
                    historia_vals.update({
                        "name": story_name_map[prop.id],
                        "tipo": "video_stories",
                    })
                    prop.tarea_historia_id = _existing_task(historia_vals) or Task.create(historia_vals)

                for task in prop.tarea_id | prop.tarea_historia_id:
                    prop._pasar_vista_previa(task)

            record.etapa = "publicaciones"

        return {
            "type": "ir.actions.act_window",
            "res_model": "project.task",
            "view_mode": "kanban,list,form",
            "domain": [
                ("project_id", "in", self.mapped("project_id").ids)
            ],
            "name": "Tareas del Proyecto",
            "context": {
                "search_default_project_id": self[:1].project_id.id if self[:1].project_id else False,
            },
        }

    def action_ver_tareas(self):
        """Las tareas de este plan; los planes antiguos no las guardaban y muestran las del proyecto."""
        self.ensure_one()
        tasks = self.publicacion_ids.tarea_id | self.publicacion_ids.tarea_historia_id
        return {
            "type": "ir.actions.act_window",
            "res_model": "project.task",
            "view_mode": "kanban,list,form",
            "name": "Tareas del plan" if tasks else "Tareas del Proyecto",
            "domain": [("id", "in", tasks.ids)] if tasks else [("project_id", "=", self.project_id.id)],
            "context": {"default_project_id": self.project_id.id},
        }

    def action_aprobar_todas(self):
        self.publicacion_ids.write({"aprobado": True})
        return True

    def previous_stage(self):
        etapa_order = [
            "ideas",
            "reunion",
            "refinar",
            "publicaciones"
        ]
        for record in self:
            if record.etapa in etapa_order:
                idx = etapa_order.index(record.etapa)
                if idx > 0:
                    record.etapa = etapa_order[idx - 1]

    def _holidays_prompt(self):
        self.ensure_one()
        partner = self.partner_id
        idioma = (partner.lang or "es_ES").split("_")[0]
        pais = partner.country_id.name or "Perú"
        ciudad = partner.city or "Lima"

        rango_texto = f"entre {self.date_start.strftime('%d/%m/%Y')} y {self.date.strftime('%d/%m/%Y')}"
        prompt = (f"Industria: {self.industria}\n"
                  f"Ubicación: {ciudad}, {pais}\n"
                  f"Idioma: {idioma}\n\n"
                  f"Sugiere entre 1 y 3 fechas relevantes para marketing en {pais}, {rango_texto}, "
                  f"incluyendo:\n"
                  f"- Días festivos o conmemorativos culturales y patrios.\n"
                  f"- Días COMERCIALES o de marketing (como Black Friday, CyberDay, Día del Padre, etc.).\n\n"
                  f"Devuelve una lista corta en texto, con cada día en una línea separada, incluyendo el nombre y la fecha aproximada.")
        return prompt

    def sugerir_dias_festivos(self):
        for record in self:
            if not record.industria:
                raise ValidationError("Por favor, define la industria del cliente antes de generar las sugerencias.")

            if not record.date_start or not record.date:
                raise ValidationError("Por favor, define un rango de fechas antes de generar las sugerencias.")

            record.dias_festivos_referencia = self._call_openai_chat_completion(
                prompt=record._holidays_prompt(),
                system_prompt=HOLIDAYS_ROLE,
                temperature=0.5,
                timeout=40,
            )

        # 🟩 Notificación + recargar vista
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "🎯 Días Festivos y Comerciales Sugeridos",
                "message": "Se generaron de 1 a 3 sugerencias según el rango de fechas, industria y ubicación del cliente.",
                "type": "success",
                "sticky": False,
                "next": {
                    "type": "ir.actions.client",
                    "tag": "reload",
                },
            },
        }

    def generate_prompt(self):
        def unique_lines(text):
            lines = [line.strip() for line in (text or "").splitlines()]
            return "; ".join(dict.fromkeys(line for line in lines if line))

        depth = {
            "minimalista": "corta y directa, solo lo esencial",
            "balanceado": "equilibrada: informa y persuade sin redundancias",
            "detallado": "explicativa: aporta contexto y resuelve dudas comunes",
        }
        for record in self:
            if not record.partner_id:
                raise ValidationError("Debes seleccionar un Cliente/Partner antes de generar el prompt.")
            if not record.industria:
                raise ValidationError("Debes definir la industria del cliente antes de generar el prompt.")
            if not record.date_start or not record.date:
                raise ValidationError("Debes definir el rango de fechas antes de generar el prompt.")
            if record.date_start > record.date:
                raise ValidationError("La fecha de inicio no puede ser mayor que la fecha final.")

            metricas = record._metrics_for_prompt()
            if metricas.get("origen") == AI_ORIGIN:
                metricas_texto = self.env["gl.social.daily"]._ai_text(metricas)
            else:
                metricas_texto = metricas.get("texto") or (json.dumps(metricas, ensure_ascii=False) if metricas else "")

            informe = ""
            if record.marketing_research_id:
                context = record.marketing_research_id.get_strategy_context(record.partner_id, record.project_id)
                informe = f"INVESTIGACIÓN APROBADA\n{context['nota']}\n{(context['informe'] or '').strip()}\n\n"

            record.promtp_ideas = (
                f"Eres especialista en marketing de {record.industria}. "
                "Usa solo los datos de abajo; no inventes información.\n\n"
                + record._prompt_client()
                + record._prompt_section("PLAN", [
                    ("Fechas", f"{record.date_start} a {record.date}"),
                    ("Redes", ", ".join(record.redes_ids.mapped("name"))),
                    ("Notas", record.notas),
                    ("Días festivos", unique_lines(record.dias_festivos_referencia)),
                    ("Competencia (solo referencia)", unique_lines(record.competencia_urls)),
                    ("Tendencias (solo referencia)", unique_lines(record.tendencias_urls)),
                ])
                + record._prompt_brand()
                + informe
                + (f"MÉTRICAS\n{metricas_texto}\n\n" if metricas_texto else "")
                + "TAREA\n"
                f"Genera exactamente {record.plan_post} posts y {record.plan_reel} reels. "
                "Un carrusel cuenta como post.\n\n"
                "REGLAS\n"
                "- Llena todos los campos. `fecha_publicacion` dentro de las fechas del plan.\n"
                "- Cumple todo lo indicado en CLIENTE y PLAN; `Usar` y `Evitar` son órdenes directas.\n"
                + ("- Usa MÉTRICAS para decidir temas, formatos, días y horas: apóyate en "
                   "`mejores_publicaciones` y evita repetir `publicaciones_mas_flojas`. Un grupo con 1 o 2 "
                   "publicaciones es una pista, no una regla. No copies textos anteriores ni cites cifras en el copy.\n"
                   if metricas_texto else "")
                + "- `titulo`: sin el tipo de contenido.\n"
                f"- `copy`: AIDA sin escribir los nombres de las etapas; redacción {depth[record.nivel_contenido]}. "
                "En varias líneas, sin líneas en blanco, con el CTA solo en la última.\n"
                "- En los reels etiqueta el guion: 1. Hook 2. Problema 3. Valor 4. Autoridad 5. CTA.\n"
                "- `texto_en_diseno`: frase principal de la pieza o de la portada del video. En un carrusel, "
                "una línea por lámina: «Lámina 1: texto».\n"
                "- Hashtags en minúsculas y sin duplicados.\n\n"
                + MATERIAL_RULES +
                "Responde SOLO este JSON, sin explicaciones:\n"
                '[{"titulo": "", "fecha_publicacion": "YYYY-MM-DD HH:MM:SS", "tipo": "post | reel | carrusel", '
                '"descripcion": "resumen y objetivo", "texto_en_diseno": "", "copy": "", '
                '"hashtags": ["#uno"], "recomendaciones": ""}]'
            )

        # --- Notificación visual ---
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "✅ Prompt IA generado",
                "message": "Cópialo, pega la respuesta JSON de la IA y aplícala.",
                "sticky": False,
                "type": "success",
                # Refresca sin recargar la página: así no se pierde la pestaña abierta.
                "next": {"type": "ir.actions.act_window_close"},
            },
        }
