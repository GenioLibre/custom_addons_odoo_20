# -*- coding: utf-8 -*-
"""Cliente de IA OpenAI-compatible (Ollama, vLLM, LM Studio, o un proveedor externo).

La IA SOLO redacta: recibe JSON compacto ya analizado por las reglas y devuelve JSON.
Nunca recibe el HTML completo -> pocos tokens.
"""
import base64
import json
import logging
import re

import requests

_logger = logging.getLogger(__name__)

SYSTEM = (
    "Eres un consultor SEO senior. Respondes SIEMPRE con JSON válido, sin texto extra. "
    "Escribes en el idioma de la web, natural, sin relleno, sin keyword stuffing y sin inventar datos "
    "(precios, premios, cifras) que no estén en el contexto."
)


class AiError(Exception):
    pass


class AiClient:
    def __init__(self, base_url, model, api_key=None, vision_model=None, timeout=180, temperature=0.3):
        self.base_url = (base_url or '').rstrip('/')
        if not self.base_url:
            raise AiError('Configura la URL del servidor de IA en Ajustes > SEO.')
        if not self.base_url.endswith('/v1'):
            self.base_url += '/v1'
        self.model = model
        self.vision_model = vision_model
        self.timeout = timeout
        self.temperature = temperature
        self.headers = {'Content-Type': 'application/json'}
        if api_key:
            self.headers['Authorization'] = 'Bearer %s' % api_key
        self.tokens_used = 0

    def _chat(self, messages, model=None, max_tokens=600):
        payload = {
            'model': model or self.model,
            'messages': [{'role': 'system', 'content': SYSTEM}] + messages,
            'temperature': self.temperature,
            'max_tokens': max_tokens,
            'response_format': {'type': 'json_object'},
        }
        try:
            resp = requests.post(self.base_url + '/chat/completions', json=payload, headers=self.headers,
                                 timeout=self.timeout)
        except requests.RequestException as e:
            raise AiError('No se pudo conectar con el servidor de IA: %s' % e)
        if resp.status_code >= 400:
            raise AiError('IA HTTP %s: %s' % (resp.status_code, resp.text[:300]))
        data = resp.json()
        self.tokens_used += (data.get('usage') or {}).get('total_tokens') or 0
        content = data['choices'][0]['message']['content'] or ''
        return _parse_json(content)

    def ping(self):
        return self._chat([{'role': 'user', 'content': 'Responde {"ok": true}'}], max_tokens=20)

    # ------------------------------------------------------------------ tareas
    def page_meta(self, ctx):
        """ctx: business, keywords, url, title, meta_description, h1, excerpt, queries, issues."""
        prompt = (
            "Propón título SEO y meta description para esta página.\n"
            "Reglas: título 45-60 caracteres con la keyword principal al inicio y la marca al final si cabe; "
            "meta description 120-155 caracteres, con beneficio y llamada a la acción. "
            "Si el título o la descripción actuales ya son buenos, devuélvelos igual.\n"
            "Usa las búsquedas reales (queries de Search Console) para elegir la keyword.\n"
            'Formato: {"seo_title": "", "meta_description": "", "focus_keyword": "", "reason": ""}\n'
            "Contexto:\n%s" % json.dumps(ctx, ensure_ascii=False)
        )
        return self._chat([{'role': 'user', 'content': prompt}], max_tokens=400)

    def image_alt(self, ctx, image_bytes=None):
        """Si hay modelo de visión e imagen, describe la imagen; si no, deduce del contexto."""
        instr = (
            "Escribe un texto alternativo (alt) de máximo 120 caracteres que describa la imagen "
            "de forma útil para accesibilidad y SEO, sin empezar con 'imagen de'. "
            'Formato: {"alt": ""}\nContexto: %s' % json.dumps(ctx, ensure_ascii=False)
        )
        if image_bytes and self.vision_model:
            b64 = base64.b64encode(image_bytes).decode()
            content = [
                {'type': 'text', 'text': instr},
                {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,%s' % b64}},
            ]
            return self._chat([{'role': 'user', 'content': content}], model=self.vision_model, max_tokens=120)
        return self._chat([{'role': 'user', 'content': instr}], max_tokens=120)

    def llms_txt(self, ctx):
        prompt = (
            "Genera el contenido de un archivo /llms.txt (formato markdown de llmstxt.org) para esta web: "
            "'# Nombre', una línea '> resumen', un párrafo de contexto y una sección '## Páginas clave' "
            "con enlaces markdown y una descripción corta cada uno. Máximo 25 enlaces.\n"
            'Formato: {"content": ""}\nContexto: %s' % json.dumps(ctx, ensure_ascii=False)
        )
        return self._chat([{'role': 'user', 'content': prompt}], max_tokens=1200)

    def audit_summary(self, ctx):
        prompt = (
            "Resume esta auditoría SEO para el cliente en máximo 8 viñetas priorizadas por impacto, "
            "incluyendo qué cambió respecto a la auditoría anterior si hay datos. "
            'Formato: {"summary": "- ...\\n- ..."}\nDatos: %s' % json.dumps(ctx, ensure_ascii=False)
        )
        return self._chat([{'role': 'user', 'content': prompt}], max_tokens=700)


def _parse_json(text):
    text = text.strip()
    # Modelos "thinking" pueden incluir <think>...</think>
    text = re.sub(r'<think>[\s\S]*?</think>', '', text).strip()
    try:
        return json.loads(text)
    except ValueError:
        m = re.search(r'\{[\s\S]*\}', text)
        if m:
            try:
                return json.loads(m.group(0))
            except ValueError:
                pass
    raise AiError('La IA no devolvió JSON válido: %s' % text[:200])
