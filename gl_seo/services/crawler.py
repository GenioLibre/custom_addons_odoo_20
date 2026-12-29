# -*- coding: utf-8 -*-
"""Rastreador ligero: robots.txt, sitemaps y extracción on-page con lxml.

No usa IA. Devuelve datos estructurados y compactos para las reglas y la IA.
"""
import hashlib
import json
import logging
import re
import time
from urllib.parse import urljoin, urlparse

import requests
from lxml import etree, html

from . import robots_policy

_logger = logging.getLogger(__name__)

USER_AGENT = 'Mozilla/5.0 (compatible; GL-SEO-Audit/1.0; +https://geniolibre.com)'

# Páginas de confianza (E-E-A-T) que se buscan en los enlaces de cada página.
TRUST_LINKS = {
    'about': r'quienes-somos|qui[eé]nes somos|sobre-nosotros|sobre nosotros|nosotros|about|acerca|empresa',
    'contact': r'contact',
    'privacy': r'privacidad|privacy|proteccion-de-datos|protecci[oó]n de datos',
    'terms': r't[eé]rminos|terminos|condiciones|terms|aviso-legal|aviso legal',
}

# Soft 404: página que responde 200 pero dice "no encontrada". Adaptado de everyinfra/seo-skills
# (Apache-2.0), scripts/site_crawl.py soft404_evidence.
SOFT404_SEGMENT = re.compile(
    r'^(?:error\s*)?404(?:\s*error)?$|^(?:error\s+404\s*)?(?:p[aá]gina|page)\s+(?:no\s+encontrada|not\s+found'
    r'|n[aã]o\s+encontrada|introuvable)$|^not\s+found$|^(?:ups|oops|vaya)$', re.I)
SOFT404_BODY = re.compile(
    r'p[aá]gina\s+no\s+encontrada|page\s+not\s+found|no\s+(?:se\s+)?(?:ha\s+)?(?:podido\s+)?encontr(?:ar|ó|amos)'
    r'\s+(?:la\s+)?p[aá]gina|la\s+p[aá]gina\s+que\s+(?:buscas|est[aá]s\s+buscando)\s+no\s+existe|error\s+404', re.I)
SOFT404_MAX_WORDS = 300
_SEGMENT_SPLIT = re.compile(r'\s*(?:[|\u2013\u2014\u00b7:\u00bb]|\s-\s)\s*')

# Texto oculto o comentarios que dan órdenes a una IA (inyección de instrucciones).
# Es texto oculto según las políticas de spam de Google y puede manipular nuestro análisis IA.
HIDDEN_INSTRUCTIONS = re.compile(
    r'(?:ignore|disregard)\s+(?:all\s+|any\s+)?(?:the\s+)?(?:previous|prior|above)\s+(?:instructions|prompts)'
    r'|ignora\s+(?:todas\s+)?(?:las\s+)?instrucciones(?:\s+anteriores|\s+previas)?'
    r'|(?:you\s+are|act\s+as)\s+(?:an?\s+)?(?:ai|assistant|chatgpt|llm|language\s+model)\b'
    r'|(?:eres|act[uú]a\s+como)\s+(?:un\s+)?(?:asistente|modelo\s+de\s+lenguaje|chatgpt)'
    r'|system\s+prompt|prompt\s+del\s+sistema'
    r'|(?:note|instructions?|message)\s+(?:to|for)\s+(?:ai|llms?|language\s+models?|assistants?)\b'
    r'|instrucciones\s+para\s+(?:la\s+)?(?:ia|inteligencia\s+artificial|asistentes?)\b', re.I)


class Crawler:
    def __init__(self, base_url, max_pages=200, timeout=20, delay=0.3):
        self.base_url = base_url.rstrip('/')
        self.host = urlparse(self.base_url).netloc
        self.max_pages = max_pages
        self.timeout = timeout
        self.delay = delay
        self.session = requests.Session()
        self.session.headers['User-Agent'] = USER_AGENT

    def _get(self, url, allow_redirects=True):
        try:
            return self.session.get(url, timeout=self.timeout, allow_redirects=allow_redirects)
        except requests.RequestException as e:
            _logger.info('Crawler: %s -> %s', url, e)
            return None

    # ------------------------------------------------------------ nivel sitio
    def site_checks(self):
        out = {'base_url': self.base_url}
        # HTTPS / redirección http -> https
        http_url = 'http://' + self.host + '/'
        r = self._get(http_url, allow_redirects=False)
        out['http_redirects_to_https'] = bool(
            r is not None and r.status_code in (301, 308) and
            (r.headers.get('Location') or '').startswith('https://'))
        # robots.txt
        r = self._get(self.base_url + '/robots.txt')
        robots = r.text if (r is not None and r.status_code == 200) else ''
        out['robots_txt'] = robots[:5000]
        out['robots_exists'] = bool(robots)
        out['robots_sitemaps'] = re.findall(r'(?im)^sitemap:\s*(\S+)', robots)
        out['robots_posture'] = robots_policy.posture(robots)
        out['robots_blocks_all'] = bool(out['robots_posture']['blocked_search_engines'])
        # llms.txt
        r = self._get(self.base_url + '/llms.txt')
        out['llms_exists'] = bool(r is not None and r.status_code == 200 and
                                  'text/html' not in (r.headers.get('Content-Type') or ''))
        # sitemap
        sitemaps = out['robots_sitemaps'] or [self.base_url + '/sitemap_index.xml', self.base_url + '/sitemap.xml']
        out['sitemap_url'] = False
        for sm in sitemaps:
            r = self._get(sm)
            if r is not None and r.status_code == 200 and b'<' in r.content[:200]:
                out['sitemap_url'] = sm
                break
        return out

    def sitemap_urls(self, sitemap_url):
        urls, queue, seen = [], [sitemap_url], set()
        while queue and len(urls) < self.max_pages:
            sm = queue.pop(0)
            if sm in seen:
                continue
            seen.add(sm)
            r = self._get(sm)
            if r is None or r.status_code != 200:
                continue
            try:
                root = etree.fromstring(r.content, parser=etree.XMLParser(recover=True, resolve_entities=False,
                                                                          no_network=True))
            except etree.XMLSyntaxError:
                continue
            if root is None:
                continue
            # Solo <url><loc> y <sitemap><loc>: Yoast añade <image:loc> dentro de cada URL y no son páginas.
            locs = [el.text.strip() for el in root.xpath('./*[local-name()="url" or local-name()="sitemap"]'
                                                          '/*[local-name()="loc"]') if el.text]
            if etree.QName(root).localname == 'sitemapindex':
                queue += locs
            else:
                urls += [u for u in locs if urlparse(u).netloc == self.host]
        return urls[:self.max_pages]

    # ------------------------------------------------------------ nivel página
    def analyze_page(self, url):
        start = time.time()
        r = self._get(url)
        elapsed = int((time.time() - start) * 1000)
        if self.delay:
            time.sleep(self.delay)
        if r is None:
            return {'url': url, 'status_code': 0, 'response_ms': elapsed}
        data = {
            'url': url,
            'final_url': r.url,
            'status_code': r.status_code,
            'response_ms': elapsed,
            'redirected': bool(r.history),
        }
        data['content_type'] = (r.headers.get('Content-Type') or '').split(';')[0].strip()
        if r.status_code != 200 or 'html' not in data['content_type']:
            return data
        doc = html.fromstring(r.content)
        for bad in doc.xpath('//script[not(@type="application/ld+json")]|//style|//noscript'):
            bad.drop_tree()
        # Texto oculto y comentarios: se revisan por si dan órdenes a una IA y se quitan del texto analizado.
        low = 'translate(@style, "ABCDEFGHIJKLMNOPQRSTUVWXYZ ", "abcdefghijklmnopqrstuvwxyz")'
        hidden_xp = ('//body//*[@hidden or @aria-hidden="true" or contains(%s, "display:none")'
                     ' or contains(%s, "visibility:hidden")]' % (low, low))
        suspicious = []
        for node in doc.xpath('//comment()') + doc.xpath(hidden_xp):
            chunk = node.text if isinstance(node, html.HtmlComment) else node.text_content()
            m = HIDDEN_INSTRUCTIONS.search(chunk or '')
            if m:
                start = max(0, m.start() - 60)
                suspicious.append(re.sub(r'\s+', ' ', chunk[start:m.end() + 80]).strip())
        for node in doc.xpath(hidden_xp):
            if node.getparent() is not None:
                node.drop_tree()
        ld_json = ' '.join(doc.xpath('//script[@type="application/ld+json"]/text()'))

        def first(xp):
            res = doc.xpath(xp)
            return (res[0].strip() if isinstance(res[0], str) else res[0].text_content().strip()) if res else ''

        text = re.sub(r'\s+', ' ', ' '.join(doc.xpath('//body//text()[not(parent::script)]'))).strip()
        imgs = doc.xpath('//img')
        missing_alt = []
        for img in imgs:
            if not (img.get('alt') or '').strip():
                src = img.get('src') or img.get('data-src') or ''
                if src and not src.startswith('data:'):
                    missing_alt.append(urljoin(url, src))
        schema_types = []
        for block in doc.xpath('//script[@type="application/ld+json"]/text()'):
            try:
                schema_types += _schema_types(json.loads(block))
            except ValueError:
                continue
        links = [urljoin(url, a) for a in doc.xpath('//a/@href')]
        internal = [l for l in links if urlparse(l).netloc == self.host]
        link_text = ' '.join('%s %s' % (a.get('href') or '', a.text_content()) for a in doc.xpath('//a'))
        trust = sorted(k for k, rx in TRUST_LINKS.items() if re.search(rx, link_text, re.I))
        h1_list = [re.sub(r'\s+', ' ', h.text_content()).strip() for h in doc.xpath('//h1')][:5]
        # Estructura de encabezados en orden. "tpl" = dentro de cabecera, pie, menú o barra lateral del tema.
        headings = []
        for h in doc.xpath('//h1|//h2|//h3|//h4|//h5|//h6')[:80]:
            tpl = bool(h.xpath('ancestor::header|ancestor::footer|ancestor::nav|ancestor::aside'))
            headings.append([int(h.tag[1]), re.sub(r'\s+', ' ', h.text_content()).strip()[:120], tpl])
        lead = ''
        for p in doc.xpath('//main//p|//article//p') or doc.xpath('//body//p'):
            ptxt = re.sub(r'\s+', ' ', p.text_content()).strip()
            if len(ptxt) >= 40:
                lead = ptxt[:400]
                break
        title = first('//title[not(ancestor::svg)]')
        data.update({
            'title': title,
            'title_count': len(doc.xpath('//title[not(ancestor::svg)]')),
            'meta_description': first('//meta[@name="description"]/@content'),
            'description_count': len(doc.xpath('//meta[@name="description"]')),
            'meta_robots': first('//meta[@name="robots"]/@content'),
            'x_robots_tag': r.headers.get('X-Robots-Tag') or '',
            'canonical': first('//link[@rel="canonical"]/@href'),
            'viewport': first('//meta[@name="viewport"]/@content'),
            'h1': h1_list,
            'headings': headings,
            'lead': lead,
            'h2_count': len(doc.xpath('//h2')),
            'h2': [re.sub(r'\s+', ' ', h.text_content()).strip()[:120] for h in doc.xpath('//h2')][:20],
            'og_title': first('//meta[@property="og:title"]/@content'),
            'og_title_count': len(doc.xpath('//meta[@property="og:title"]')),
            'og_desc_count': len(doc.xpath('//meta[@property="og:description"]')),
            'theme': theme_name(doc),
            'builder': builder_name(r.text),
            'og_image': first('//meta[@property="og:image"]/@content'),
            'lang': first('//html/@lang'),
            'hreflang_count': len(doc.xpath('//link[@rel="alternate"][@hreflang]')),
            'schema_types': sorted(set(schema_types)),
            'word_count': len(text.split()),
            'excerpt': text[:600],
            'text_sample': text[:4000],
            'img_count': len(imgs),
            'img_missing_alt': missing_alt[:30],
            'internal_links': len(set(internal)),
            'trust_links': trust,
            'has_date': bool(doc.xpath('//meta[@property="article:published_time"]|//time[@datetime]'))
                        or 'datePublished' in ld_json,
            'has_author': bool(doc.xpath('//meta[@name="author"]|//a[@rel="author"]|//*[contains(@class, "author")]'))
                          or '"author"' in ld_json,
            'soft404': soft404_evidence(title, h1_list, text),
            'hidden_instructions': suspicious[:3],
            'content_hash': hashlib.sha1(text.encode('utf-8', 'ignore')).hexdigest(),
        })
        return data


BUILDERS = (  # (nombre, señal en el HTML)
    ('WPBakery', re.compile(r'js_composer|\bvc_row\b|wpb_wrapper', re.I)),
    ('Elementor', re.compile(r'elementor-element|/plugins/elementor/', re.I)),
    ('Divi', re.compile(r'et_pb_section|/themes/Divi/', re.I)),
    ('Gutenberg', re.compile(r'wp-block-', re.I)),
)


def builder_name(text):
    """Constructor de páginas que se usó (para decir dónde editar). Gutenberg solo si no hay otro."""
    for name, rx in BUILDERS:
        if rx.search(text or ''):
            return name
    return ''


THEME_RE = re.compile(r'/wp-content/themes/([a-z0-9_-]+)/', re.I)


def theme_name(doc):
    """Tema de WordPress según las rutas de sus CSS/JS (sin el sufijo -child)."""
    for url in doc.xpath('//link/@href|//script/@src'):
        m = THEME_RE.search(url)
        if m:
            return re.sub(r'[-_]child$', '', m.group(1).lower())
    return ''


def soft404_evidence(title, h1s, text):
    """Devuelve la evidencia de soft 404 (título, H1 o texto corto) o ''."""
    for seg in _SEGMENT_SPLIT.split(title or ''):
        if SOFT404_SEGMENT.match(seg.strip(' .!¡')):
            return 'título: %s' % title[:120]
    for h in h1s or []:
        if any(SOFT404_SEGMENT.match(seg.strip(' .!¡')) for seg in _SEGMENT_SPLIT.split(h)):
            return 'H1: %s' % h[:120]
    if len((text or '').split()) < SOFT404_MAX_WORDS:
        m = SOFT404_BODY.search(text or '')
        if m:
            return 'texto: …%s…' % m.group(0)
    return ''


def _schema_types(node):
    out = []
    if isinstance(node, list):
        for n in node:
            out += _schema_types(n)
    elif isinstance(node, dict):
        t = node.get('@type')
        if isinstance(t, list):
            out += [str(x) for x in t]
        elif t:
            out.append(str(t))
        for key in ('@graph', 'mainEntity', 'itemListElement'):
            if key in node:
                out += _schema_types(node[key])
    return out
