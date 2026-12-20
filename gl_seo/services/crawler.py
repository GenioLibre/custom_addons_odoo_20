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

_logger = logging.getLogger(__name__)

USER_AGENT = 'Mozilla/5.0 (compatible; GL-SEO-Audit/1.0; +https://geniolibre.com)'
AI_BOTS = ['GPTBot', 'OAI-SearchBot', 'ChatGPT-User', 'ClaudeBot', 'Claude-SearchBot', 'anthropic-ai',
           'Google-Extended', 'PerplexityBot', 'CCBot', 'Applebot-Extended', 'Bytespider', 'meta-externalagent']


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
        out['robots_blocks_all'] = bool(re.search(r'(?im)^user-agent:\s*\*\s*$[\s\S]*?^disallow:\s*/\s*$', robots))
        out['robots_sitemaps'] = re.findall(r'(?im)^sitemap:\s*(\S+)', robots)
        out['ai_bots_mentioned'] = [b for b in AI_BOTS if re.search(r'(?im)^user-agent:\s*%s\s*$' % re.escape(b), robots)]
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
            locs = [el.text.strip() for el in root.iter('{*}loc') if el.text]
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
        if r.status_code != 200 or 'html' not in (r.headers.get('Content-Type') or ''):
            return data
        doc = html.fromstring(r.content)
        for bad in doc.xpath('//script[not(@type="application/ld+json")]|//style|//noscript'):
            bad.drop_tree()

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
        data.update({
            'title': first('//title'),
            'meta_description': first('//meta[@name="description"]/@content'),
            'meta_robots': first('//meta[@name="robots"]/@content'),
            'canonical': first('//link[@rel="canonical"]/@href'),
            'h1': [h.text_content().strip() for h in doc.xpath('//h1')][:5],
            'h2_count': len(doc.xpath('//h2')),
            'h2': [re.sub(r'\s+', ' ', h.text_content()).strip()[:120] for h in doc.xpath('//h2')][:20],
            'og_title': first('//meta[@property="og:title"]/@content'),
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
            'content_hash': hashlib.sha1(text.encode('utf-8', 'ignore')).hexdigest(),
        })
        return data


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
