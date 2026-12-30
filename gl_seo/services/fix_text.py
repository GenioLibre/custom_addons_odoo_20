# -*- coding: utf-8 -*-
"""Texto de una solución de la IA: formato para pegar en WordPress y aviso de datos sin comprobar."""
import re

from markupsafe import Markup, escape

from odoo.tools import html_sanitize

HTML_TAG = re.compile(r'</?(?:h[1-6]|p|ul|ol|li|strong|em|br|a|table|div)\b', re.I)
CODE = re.compile(r'<(?:script|style|\?php)\b|^\s*[{\[]\s*"|^\s*(?:User-agent|RewriteRule|RewriteEngine)\b', re.I | re.M)
IMAGE = re.compile(r'!\[[^\]]*\]\([^)]*\)|<img\b[^>]*>', re.I)
FIGURE = re.compile(r'(?:S/|US\$|\$|€)\s*\d[\d.,]*|\d+(?:[.,]\d+)?\s*(?:%|€|cm\b|mm\b|kg\b|gsm\b|g/m|años?\b|meses\b|días?\b|horas?\b)',
                    re.I)


def content_html(text, kind=None):
    """HTML limpio para ver y copiar. Acepta HTML, Markdown (respuestas de un chat) o código."""
    text = (text or '').strip()
    if not text:
        return False
    if CODE.search(text) or (kind == 'tecnico' and not HTML_TAG.search(text)):
        return Markup('<pre>%s</pre>') % text
    text = IMAGE.sub('', text)
    if HTML_TAG.search(text):
        return html_sanitize(text, sanitize_attributes=True, sanitize_style=True)
    return _markdown(text)


def _inline(text):
    return Markup(re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', str(escape(text.strip()))))


def _markdown(text):
    if '\n' not in text:
        # Algunos modelos devuelven todo en una línea: se separan al menos títulos y viñetas.
        text = re.sub(r'\s+(?=#{1,6}\s)|\s+(?=- (?:\*\*|"))', '\n', text)
    out, items = [], []

    def close():
        if items:
            out.append(Markup('<ul>%s</ul>') % Markup().join(Markup('<li>%s</li>') % i for i in items))
            items.clear()

    for line in filter(None, (raw.strip() for raw in text.splitlines())):
        bullet = re.match(r'[-*•]\s+(.+)', line)
        if bullet:
            items.append(_inline(bullet.group(1)))
            continue
        close()
        head = re.match(r'(#{1,6})\s+(.+)', line)
        if head:
            level = max(2, len(head.group(1)))
            out.append(Markup('<h%s>%s</h%s>') % (level, _inline(head.group(2)), level))
        else:
            out.append(Markup('<p>%s</p>') % _inline(line))
    close()
    return Markup().join(out)


def unverified(text, source):
    """Avisos sobre datos del texto que no salen en la web: la IA a veces los inventa."""
    def flat(value):
        return re.sub(r'\s+', '', value).lower()

    text, known = text or '', flat(source or '')
    found = list(dict.fromkeys(m.strip().rstrip('.,') for m in FIGURE.findall(text)))
    figures = [f for f in found if not re.search(r'(?<!\d)' + re.escape(flat(f)), known)]
    notes = []
    if figures:
        notes.append('Comprueba estas cifras, no salen en la web: %s' % ', '.join(figures))
    if re.search(r'testimonio|opiniones de (?:nuestros )?clientes', text, re.I) and 'testimonio' not in known:
        notes.append('Quita los testimonios o pon unos reales: la web no tiene y la IA los pudo inventar')
    if IMAGE.search(text):
        notes.append('Las imágenes se quitaron del texto: súbelas tú desde la Biblioteca de medios')
    return notes
