# -*- coding: utf-8 -*-
"""Textos de redes listos para el PDF. wkhtmltopdf no dibuja emojis a color ni parte bien las letras
«elegantes» (𝗤𝘂𝗶𝗲𝗿𝗲𝘀): salen cuadros. Los emojis van como imagen y las letras, normales."""
import base64
import re
import unicodedata
from functools import lru_cache
from io import BytesIO

from markupsafe import Markup, escape
from PIL import Image, ImageDraw, ImageFont

from odoo.tools.misc import file_path

FONT = "gl_geniolibre/static/src/fonts/NotoColorEmoji-Bitmap.ttf"
FONT_SIZE = 109  # El único tamaño que trae la fuente.
FANCY = re.compile("[\U0001D400-\U0001D7FF\uFF01-\uFF5E]+")
_ONE = "[\u203C\u2049\u2122\u2139\u2194-\u21AA\u231A-\u23FF\u24C2\u25AA-\u25FE\u2600-\u27BF\u2934\u2935" \
       "\u2B05-\u2B55\u3030\u303D\u3297\u3299\U0001F000-\U0001FAFF]"
_PART = f"{_ONE}\uFE0F?[\U0001F3FB-\U0001F3FF]?[\U000E0020-\U000E007F]*"
EMOJI = re.compile(
    f"[\U0001F1E6-\U0001F1FF]{{2}}|[0-9#*]\uFE0F?\u20E3|{_PART}(?:\u200D{_PART})*")
# Restos sueltos que no se ven y saldrían como cuadro.
LEFTOVERS = re.compile("[\u200B-\u200F\u2060\uFE00-\uFE0F\uFEFF\U000E0000-\U000E007F]")


@lru_cache(maxsize=1)
def _font():
    return ImageFont.truetype(file_path(FONT), FONT_SIZE)


@lru_cache(maxsize=512)
def emoji_image(emoji):
    """data:image/png del emoji, o "" si la fuente no lo tiene."""
    try:
        canvas = Image.new("RGBA", (FONT_SIZE * 8, 160), (0, 0, 0, 0))
        ImageDraw.Draw(canvas).text((0, 0), emoji, font=_font(), embedded_color=True)
        box = canvas.getbbox()
        if not box:
            return ""
        image = canvas.crop(box)
        image.thumbnail((144, 48))
        output = BytesIO()
        image.save(output, "PNG")
    except (OSError, ValueError):
        return ""
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode()


def report_text(text, limit=0):
    """HTML seguro del texto. Con `limit`, corta entre palabras y pone puntos suspensivos."""
    text = text or ""
    cut = limit and len(text) >= limit  # Antes de normalizar: el texto puede llegar ya cortado.
    text = FANCY.sub(lambda match: unicodedata.normalize("NFKC", match[0]), text)
    text = unicodedata.normalize("NFC", text)
    if cut:
        text = (text[:limit].rsplit(None, 1) or [""])[0].rstrip(" ,.;:¡¿") + "…"
    parts, start = [], 0
    for match in EMOJI.finditer(text):
        parts.append(escape(LEFTOVERS.sub("", text[start:match.start()])))
        image = emoji_image(match[0])
        if image:
            parts.append(Markup('<img class="mk-emoji" alt="" src="%s"/>') % image)
        start = match.end()
    parts.append(escape(LEFTOVERS.sub("", text[start:])))
    return Markup("").join(parts)
