# -*- coding: utf-8 -*-
"""Oportunidades a partir de Search Console (sin IA).

Adaptado de everyinfra/seo-skills (Apache-2.0), scripts/gsc_mining.py y scripts/question_align.py:
https://github.com/everyinfra/seo-skills
Los umbrales son criterio de ese proyecto, NO de Google: sirven para ordenar y sugerir.
Ajustarlos aquí (ver README > Mantenimiento de reglas).
"""
import re
import unicodedata

# CTR esperado por posición (curva orientativa, no oficial).
EXPECTED_CTR = [(1, .28), (2, .15), (3, .11), (5, .07), (10, .03), (20, .01), (999, .005)]

STRIKING_POS = (5, 20)        # búsquedas "a un empujón" del top
STRIKING_MIN_IMPR = 20
LOW_CTR_MAX_POS = 10          # CTR bajo solo tiene sentido en la primera página
LOW_CTR_MIN_IMPR = 50
LOW_CTR_GAP = 0.02            # 2 puntos por debajo de lo esperado
ZERO_CLICK_MIN_IMPR = 20
CANNIBAL_SHARE = 0.20         # la 2.ª página se lleva >= 20 % de las impresiones
CANNIBAL_MIN_IMPR = 10
DECAY_MIN_CLICKS = 10         # clics del periodo anterior
DECAY_DROP = 0.25             # caída >= 25 %
ANONYMIZED_SHARE = 0.20       # si las búsquedas visibles son < 20 % de las impresiones, no se juzga cobertura
GAP_COVERAGE = 0.5            # menos de la mitad de las palabras de la búsqueda en el título = hueco

STOPWORDS = set('''
a al ante con contra de del desde el en entre es la las lo los o para por que se sin sobre su sus un una unas
unos y e u mi mis tu tus como cual cuales donde cuando cuanto the of and or for to in on with at by is are
'''.split())

_LANG_SEG = re.compile(r'^/([a-z]{2}(?:-[a-z]{2,4})?)(?=/|$)', re.I)


def expected_ctr(pos):
    for limit, ctr in EXPECTED_CTR:
        if pos <= limit:
            return ctr
    return .005


def url_key(url):
    """Clave para emparejar URLs de Search Console con las rastreadas (sin #, sin barra final)."""
    return (url or '').split('#', 1)[0].rstrip('/')


def _lang_and_path(url):
    path = re.sub(r'^https?://[^/]+', '', url_key(url)) or '/'
    m = _LANG_SEG.match(path)
    return (m.group(1).lower(), path[m.end():] or '/') if m else ('default', path)


def _fold(text):
    text = unicodedata.normalize('NFKD', (text or '').lower())
    return ''.join(c for c in text if not unicodedata.combining(c))


def terms(text):
    """Palabras significativas (sin tildes, sin palabras vacías, >= 2 letras)."""
    return [w for w in re.findall(r'[a-z0-9ñ]{2,}', _fold(text)) if w not in STOPWORDS]


def coverage(query, text):
    """Proporción de palabras de la búsqueda presentes en el texto, y las que faltan."""
    q = list(dict.fromkeys(terms(query)))
    if not q:
        return 1.0, []
    have = set(terms(text))
    missing = [w for w in q if w not in have]
    return 1 - len(missing) / len(q), missing


def group_by_page(rows):
    """Filas query×page de la API -> {url_key: [ {query, clicks, impressions, ctr, position} ]} ordenadas."""
    out = {}
    for r in rows:
        keys = r.get('keys') or []
        if len(keys) < 2:
            continue
        out.setdefault(url_key(keys[1]), []).append({
            'query': keys[0], 'clicks': r.get('clicks', 0), 'impressions': r.get('impressions', 0),
            'ctr': r.get('ctr', 0), 'position': round(r.get('position', 0), 1)})
    for lst in out.values():
        lst.sort(key=lambda q: -q['impressions'])
    return out


def cannibalization(rows, brand_terms=()):
    """Búsquedas donde >= 2 páginas del mismo idioma se reparten las impresiones.

    Devuelve {url_key: [ {query, impressions, pages: [(url, impr, pos)]} ]} para cada página implicada.
    /en/x y /es/x se consideran versiones de idioma, no competencia; #anclas cuentan como la misma página.
    """
    by_query = {}
    for r in rows:
        keys = r.get('keys') or []
        if len(keys) < 2:
            continue
        query, url = keys[0], keys[1]
        if any(b and b in _fold(query) for b in brand_terms):
            continue
        lang, path = _lang_and_path(url)
        page = by_query.setdefault(query, {}).setdefault(lang, {}).setdefault(
            path, {'url': url_key(url), 'impr': 0.0, 'posw': 0.0})
        page['impr'] += r.get('impressions', 0)
        page['posw'] += r.get('position', 0) * r.get('impressions', 0)
    out = {}
    for query, langs in by_query.items():
        for pages in langs.values():
            if len(pages) < 2:
                continue
            ranked = sorted(pages.values(), key=lambda p: -p['impr'])
            total = sum(p['impr'] for p in ranked)
            if total < CANNIBAL_MIN_IMPR or ranked[1]['impr'] / total < CANNIBAL_SHARE:
                continue
            item = {'query': query, 'impressions': int(total),
                    'pages': [(p['url'], int(p['impr']), round(p['posw'] / p['impr'], 1) if p['impr'] else None)
                              for p in ranked[:4]]}
            for p in ranked:
                out.setdefault(p['url'], []).append(item)
    return out


def page_insights(page, queries, prev_clicks=None, cannibal=None):
    """Oportunidades de una página.

    page: {'title', 'h1' (str), 'lead' (primer texto), 'meta_description', 'clicks', 'impressions', 'ctr' (0-1),
           'position'}
    queries: búsquedas visibles de la página (group_by_page).
    Devuelve una lista de dicts {code, severity, message, recommendation, fixable, data}.
    """
    out = []
    impr, clicks = page.get('impressions') or 0, page.get('clicks') or 0
    pos, ctr = page.get('position') or 0, page.get('ctr') or 0
    visible_impr = sum(q['impressions'] for q in queries)
    anonymized = impr and visible_impr < ANONYMIZED_SHARE * impr

    def add(code, severity, message, recommendation, fixable=False, data=None):
        out.append({'code': code, 'severity': severity, 'message': message[:250],
                    'recommendation': recommendation[:250], 'fixable': fixable, 'data': data or {}})

    # 1) Búsquedas cerca del top
    striking = [q for q in queries
                if STRIKING_POS[0] <= q['position'] <= STRIKING_POS[1] and q['impressions'] >= STRIKING_MIN_IMPR]
    if striking:
        names = ', '.join('"%s" (pos. %s)' % (q['query'], q['position']) for q in striking[:3])
        add('gsc_striking', 'medium', 'Cerca de los primeros puestos para: %s.' % names,
            'Reforzar esas búsquedas en título, H2 y contenido, y enlazar la página desde otras del sitio.',
            data={'queries': striking[:5]})

    # 2) CTR bajo para su posición (solo primera página)
    if 1 <= pos <= LOW_CTR_MAX_POS and impr >= LOW_CTR_MIN_IMPR:
        gap = round(expected_ctr(pos) - ctr, 4)
        if gap > LOW_CTR_GAP:
            add('gsc_low_ctr', 'medium',
                'CTR %.1f %% en posición %.1f; lo esperable ronda %.0f %%.' % (ctr * 100, pos, expected_ctr(pos) * 100),
                'Reescribir título y meta description con las palabras de las búsquedas y un beneficio claro.',
                fixable=True)

    # 3) Impresiones sin clics
    if impr >= ZERO_CLICK_MIN_IMPR and clicks == 0 and pos <= LOW_CTR_MAX_POS:
        add('gsc_zero_clicks', 'medium', '%d impresiones y 0 clics en los últimos 28 días.' % impr,
            'Revisar que el título responda a lo que se busca; mirar el resultado en Google.', fixable=True)

    # 4) Palabras de la búsqueda principal que faltan en título o primer párrafo
    top = next((q for q in queries if q['impressions'] >= 3), None)
    if top and not anonymized and pos <= LOW_CTR_MAX_POS:
        cov_t, miss_t = coverage(top['query'], page.get('title'))
        cov_l, miss_l = coverage(top['query'], '%s %s' % (page.get('lead') or '', page.get('meta_description') or ''))
        if cov_t < GAP_COVERAGE:
            add('gsc_title_gap', 'medium',
                'El título no usa las palabras de la búsqueda principal "%s" (faltan: %s).' % (
                    top['query'], ', '.join(miss_t)),
                'Incluir esas palabras de forma natural en el título.', fixable=True,
                data={'query': top['query'], 'missing': miss_t})
        if cov_l < GAP_COVERAGE:
            add('gsc_lead_gap', 'low',
                'El primer párrafo y la meta no responden a "%s" (faltan: %s).' % (top['query'], ', '.join(miss_l)),
                'Responder a esa búsqueda en la primera frase del contenido.',
                data={'query': top['query'], 'missing': miss_l})

    # 5) Caída de clics
    if prev_clicks is not None and prev_clicks >= DECAY_MIN_CLICKS:
        change = (clicks - prev_clicks) / float(prev_clicks)
        if change <= -DECAY_DROP:
            add('gsc_decay', 'high' if change <= -0.5 else 'medium',
                'Clics bajaron de %d a %d (%.0f %%) frente a los 28 días anteriores.' % (
                    prev_clicks, clicks, change * 100),
                'Comprobar si cambió el contenido, el título o la posición; actualizar el contenido si quedó viejo.')

    # 6) Canibalización
    for item in (cannibal or [])[:2]:
        others = ', '.join('%s (%d impr.)' % (u, i) for u, i, _p in item['pages'][:3])
        add('gsc_cannibal', 'medium', 'Varias páginas compiten por "%s": %s.' % (item['query'], others),
            'Elegir una página principal para esa búsqueda: fusionar, diferenciar el enfoque o enlazar a la principal.',
            data=item)
    return out
