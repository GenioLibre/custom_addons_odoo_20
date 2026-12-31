# -*- coding: utf-8 -*-
"""Reglas SEO deterministas (sin IA). Cada regla devuelve issues:

{'code', 'severity' (critical|high|medium|low), 'message', 'recommendation', 'fixable'}
``fixable`` = el módulo puede generar una propuesta automática para ese issue.
"""

import re

from . import robots_policy

TITLE_MIN, TITLE_MAX = 30, 60
DESC_MIN, DESC_MAX = 70, 160
THIN_CONTENT = 300


def _issue(code, severity, message, recommendation='', fixable=False):
    return {'code': code, 'severity': severity, 'message': message,
            'recommendation': recommendation, 'fixable': fixable}


# Páginas que no aportan nada en Google: se auditan aparte y se propone no indexarlas.
WC_ROLES = {'cart': 'Carrito', 'checkout': 'Checkout', 'myaccount': 'Mi cuenta'}
TECHNICAL_PATTERNS = [
    (r'/(cart|carrito|cesta)(/|$)', 'Carrito'),
    (r'/(checkout|finalizar-compra|pagar)(/|$)', 'Checkout'),
    (r'/(my-account|mi-cuenta)(/|$)', 'Mi cuenta'),
    (r'/(order-received|pedido-recibido|thank-you|gracias)(/|$)', 'Página de gracias'),
    (r'/(wp-login\.php|wp-admin|login|acceder)(/|$)', 'Acceso'),
    (r'/(search|buscar)/|[?&]s=', 'Búsqueda interna'),
    (r'[?&](add-to-cart|orderby|filter_[a-z_]+)=', 'URL con parámetros'),
    (r'/(tag|etiqueta|product-tag|etiqueta-producto)/', 'Archivo de etiquetas'),
    (r'/(author|autor)/', 'Archivo de autor'),
    (r'/\d{4}/(\d{2}/)?$', 'Archivo de fecha'),
    (r'/feed/?$', 'Feed'),
    (r'/attachment/|[?&]attachment_id=', 'Adjunto'),
]


def technical_reason(url, special=''):
    """Motivo por el que la URL es técnica (no debería indexarse) o '' si es una página normal."""
    if special in WC_ROLES:
        return WC_ROLES[special]
    low = (url or '').lower()
    for pattern, reason in TECHNICAL_PATTERNS:
        if re.search(pattern, low):
            return reason
    return ''


def is_excluded(url, patterns):
    """Exclusiones manuales de la web: una por línea, la URL se ignora si contiene el texto."""
    low = (url or '').lower()
    return any(p and p in low for p in (x.strip().lower() for x in (patterns or '').splitlines()))


def technical_rules(page, reason, can_fix):
    """Para páginas técnicas solo importa que no se indexen."""
    if page.get('status_code') != 200:
        return []
    noindex = 'noindex' in (page.get('meta_robots') or '').lower()
    if not noindex:
        return [_issue('technical_indexable', 'medium', 'Página técnica indexable (%s).' % reason,
                       'No indexar: en el plugin SEO (Rank Math o Yoast), pestaña avanzada de la página > No index.'
                       if can_fix else 'Desactivar este tipo de archivo en el plugin SEO (Rank Math > Títulos y meta, o Yoast > Ajustes).',
                       can_fix)]
    return [_issue('technical_in_sitemap', 'low', 'Página técnica con noindex pero incluida en el sitemap (%s).' % reason,
                   'Marcarla como "No indexar" en el plugin SEO la saca del sitemap.' if can_fix
                   else 'Desactivar este tipo de archivo en el plugin SEO (Rank Math > Títulos y meta, o Yoast > Ajustes).', can_fix)]


def site_rules(site):
    issues = []
    if not site.get('http_redirects_to_https'):
        issues.append(_issue('https_redirect', 'high', 'HTTP no redirige con 301 a HTTPS.',
                             'Forzar HTTPS con redirección 301 (cPanel > Dominios > Force HTTPS).'))
    if not site.get('robots_exists'):
        issues.append(_issue('robots_missing', 'medium', 'No existe robots.txt.',
                             'Publicar robots.txt con la ruta del sitemap.', fixable=True))
    if site.get('robots_exists') and not site.get('robots_sitemaps'):
        issues.append(_issue('robots_no_sitemap', 'low', 'robots.txt no declara el sitemap.',
                             'Añadir línea "Sitemap: <url>".', fixable=True))
    if not site.get('sitemap_url'):
        issues.append(_issue('sitemap_missing', 'high', 'No se encontró sitemap XML.',
                             'Activar el sitemap XML en el plugin SEO (Rank Math o Yoast).'))
    if not site.get('llms_exists'):
        issues.append(_issue('llms_missing', 'low', 'No existe /llms.txt (guía para buscadores con IA).',
                             'Publicar llms.txt con la descripción del negocio y páginas clave.', fixable=True))
    issues += robots_rules(site)
    home = site.get('home') or {}
    if home:
        if not home.get('lang'):
            issues.append(_issue('lang_missing', 'low', 'La portada no declara el idioma (<html lang>).',
                                 'Revisar Ajustes > Generales > Idioma del sitio en WordPress.'))
        missing = [TRUST_PAGE_NAMES[k] for k in TRUST_PAGE_NAMES if k not in (site.get('trust_links') or [])]
        if missing:
            issues.append(_issue('trust_pages_missing', 'medium' if len(missing) > 1 else 'low',
                                 'No se encontraron enlaces a: %s.' % ', '.join(missing),
                                 'Crear esas páginas y enlazarlas desde el menú o el pie: dan confianza (E-E-A-T).'))
    psi = site.get('pagespeed') or {}
    if psi:
        if psi.get('lcp_ms') and psi['lcp_ms'] > 2500:
            issues.append(_issue('cwv_lcp', 'high', 'LCP real de %.1fs (>2.5s).' % (psi['lcp_ms'] / 1000.0),
                                 'Optimizar imagen principal, caché y hosting.'))
        if psi.get('inp_ms') and psi['inp_ms'] > 200:
            issues.append(_issue('cwv_inp', 'medium', 'INP real de %sms (>200ms).' % psi['inp_ms'],
                                 'Reducir JavaScript de terceros y plugins pesados.'))
        if psi.get('cls') is not None and psi['cls'] > 0.1:
            issues.append(_issue('cwv_cls', 'medium', 'CLS real de %.2f (>0.1).' % psi['cls'],
                                 'Definir width/height en imágenes y reservar espacio a banners.'))
    if site.get('home_schema_types') is not None:
        types = set(site['home_schema_types'])
        if not types & {'Organization', 'LocalBusiness', 'Corporation', 'ProfessionalService', 'Store',
                        'Restaurant', 'LodgingBusiness', 'Hotel'}:
            issues.append(_issue('schema_org_missing', 'medium', 'La portada no tiene schema Organization/LocalBusiness.',
                                 'Completar los datos de la empresa en el plugin SEO (Rank Math > Títulos y meta > Local SEO, o Yoast > Ajustes > Organización).'))
    if site.get('gtm_tags') is not None:
        types = {t.get('type') for t in site['gtm_tags']}
        if not types & {'gaawc', 'googtag', 'gaawe'}:
            issues.append(_issue('gtm_no_ga4', 'medium', 'El contenedor GTM publicado no tiene etiqueta de GA4.',
                                 'Añadir la etiqueta de Google (GA4) en Tag Manager.'))
    return issues


TRUST_PAGE_NAMES = {'about': 'Quiénes somos', 'contact': 'Contacto', 'privacy': 'Política de privacidad',
                    'terms': 'Términos o aviso legal'}


def robots_rules(site):
    """Bots bloqueados por función. Lógica de robots_policy (adaptada de everyinfra/seo-skills)."""
    p = site.get('robots_posture') or {}
    if not p:
        return []
    issues = []
    if p.get('blocked_search_engines'):
        issues.append(_issue('robots_blocks_all', 'critical',
                             'robots.txt bloquea a %s.' % ', '.join(p['blocked_search_engines']),
                             'Revisar Ajustes > Lectura en WordPress y robots.txt.'))
    policy = site.get('ai_policy')
    if p.get('blocked_ai_search') and policy != 'block_all':
        issues.append(_issue('ai_search_blocked', 'high',
                             'robots.txt bloquea bots de búsqueda con IA: %s. La web no saldrá en sus respuestas.'
                             % ', '.join(p['blocked_ai_search']),
                             'Permitirlos; para no ceder contenido al entrenamiento basta con bloquear GPTBot, '
                             'ClaudeBot, Google-Extended y similares.',
                             fixable=_plugin_can_fix(p['blocked_ai_search'])))
    if p.get('blocked_ai_user') and policy not in ('block_all',):
        issues.append(_issue('ai_user_blocked', 'low',
                             'robots.txt bloquea la lectura bajo petición del usuario: %s.'
                             % ', '.join(p['blocked_ai_user']),
                             'Si un usuario pide a ChatGPT o Claude leer la web, no podrán.',
                             fixable=_plugin_can_fix(p['blocked_ai_user'])))
    wrong = robots_policy.policy_mismatch(p.get('managed_state'), policy)
    if wrong:
        issues.append(_issue('ai_policy_mismatch', 'low',
                             'robots.txt no aplica la política de bots IA elegida (difieren: %s).'
                             % ', '.join(wrong[:6]),
                             'Aplicar la política desde la propuesta de robots.txt.', fixable=True))
    return issues


def _plugin_can_fix(bots):
    """La propuesta de robots.txt solo arregla los bots que gestiona el plugin."""
    return bool(set(bots) & set(robots_policy.PLUGIN_MANAGED))


def cross_page_rules(pages):
    """Reglas entre páginas. pages: {url: datos del rastreo} solo de páginas de contenido con HTTP 200.

    Devuelve {url: [issues]}. Duplicados y canonical hacia páginas rotas o con noindex
    (adaptado de everyinfra/seo-skills, scripts/site_crawl.py).
    """
    out = {}
    for field, code, label, fixable in (('title', 'dup_title', 'título', True),
                                       ('meta_description', 'dup_desc', 'meta description', True),
                                       ('h1', 'dup_h1', 'H1', False)):
        groups = {}
        for url, d in pages.items():
            if _noindexed(d):
                continue
            val = d.get(field)
            val = (val[0] if val else '') if isinstance(val, list) else (val or '')
            key = re.sub(r'\s+', ' ', val).strip().lower()
            if key:
                groups.setdefault(key, []).append(url)
        for urls in groups.values():
            if len(urls) < 2:
                continue
            for url in urls:
                others = [u for u in urls if u != url]
                out.setdefault(url, []).append(_issue(
                    code, 'medium', 'El %s se repite en %d páginas más: %s' % (label, len(others), ', '.join(others[:3])),
                    'Escribir un %s distinto para cada página.' % label, fixable))
    norm = {u.rstrip('/'): d for u, d in pages.items()}
    for url, d in pages.items():
        can = (d.get('canonical') or '').rstrip('/')
        target = norm.get(can)
        if can and can != url.rstrip('/') and target is not None and _noindexed(target):
            out.setdefault(url, []).append(_issue(
                'canonical_to_noindex', 'high', 'El canonical apunta a una página con noindex: %s' % can,
                'Apuntar el canonical a una página indexable o a la propia URL.'))
    return out


def _noindexed(d):
    return 'noindex' in ('%s %s' % (d.get('meta_robots') or '', d.get('x_robots_tag') or '')).lower()


def heading_rules(headings):
    """Saltos de nivel (H2 -> H4) y encabezados vacíos, solo en el contenido (no cabecera/pie del tema)."""
    if not headings:
        return []
    issues, prev, skips, empty = [], 0, [], 0
    for level, text, tpl in headings:
        if tpl:
            continue
        if not text:
            empty += 1
        if prev and level > prev + 1:
            skips.append('H%s → H%s ("%s")' % (prev, level, text[:40]))
        prev = level
    if skips:
        issues.append(_issue('heading_skip', 'low', 'Saltos de nivel en encabezados: %s' % '; '.join(skips[:3]),
                             'Usar los niveles en orden (H2, luego H3...). Ver pestaña Encabezados de la página.'))
    if empty:
        issues.append(_issue('heading_empty', 'low', '%s encabezado(s) vacío(s).' % empty,
                             'Quitar el encabezado o darle texto: suele ser un elemento del maquetador sin rellenar.'))
    return issues


def page_rules(page):
    issues = []
    status = page.get('status_code')
    if status != 200:
        issues.append(_issue('http_status', 'critical' if status in (0, 404, 500) else 'medium',
                             'La URL del sitemap responde %s.' % status,
                             'Quitar del sitemap o corregir/redirigir la URL.'))
        return issues
    if page.get('content_type') and 'html' not in page['content_type']:
        return issues  # imagen, PDF...: no es una página
    if page.get('soft404'):
        issues.append(_issue('soft_404', 'high', 'Responde 200 pero parece una página "no encontrada" (%s).'
                             % page['soft404'], 'Devolver un 404 real o redirigir con 301 a la página correcta.'))
    if page.get('hidden_instructions'):
        issues.append(_issue('hidden_ai_instructions', 'high',
                             'Texto oculto con órdenes para IA: "%s"' % page['hidden_instructions'][0][:150],
                             'Eliminarlo: Google lo trata como texto oculto (spam) y puede ser un hackeo.'))
    robots = ('%s %s' % (page.get('meta_robots') or '', page.get('x_robots_tag') or '')).lower()
    if 'noindex' in robots:
        where = 'cabecera X-Robots-Tag' if 'noindex' in (page.get('x_robots_tag') or '').lower() else 'meta robots'
        issues.append(_issue('noindex', 'high', 'Página en el sitemap con noindex (%s).' % where,
                             'Quitar el noindex en el plugin SEO o sacar la URL del sitemap.'))
    if 'nosnippet' in robots:
        issues.append(_issue('nosnippet', 'medium', 'La página prohíbe el fragmento en resultados (nosnippet).',
                             'Quitarlo salvo que sea intencional: Google y Bing no mostrarán descripción.'))
    if page.get('title_count', 1) > 1 or page.get('description_count', 1) > 1:
        issues.append(_issue('meta_multiple', 'low', 'Varias etiquetas title o meta description en la página.',
                             'Suele ser el tema u otro plugin duplicando la del plugin SEO: dejar solo una.'))
    if page.get('og_title_count', 1) > 1 or page.get('og_desc_count', 1) > 1:
        theme = page.get('theme') or ''
        issues.append(_issue(
            'og_duplicate', 'medium',
            'Etiquetas Open Graph duplicadas (%s og:title): al compartir en WhatsApp o Facebook puede salir el '
            'título o la descripción equivocados.' % page.get('og_title_count'),
            'Suele ser el tema%s añadiendo su propio SEO/Open Graph además de Rank Math o Yoast: desactivar la '
            'opción de SEO u Open Graph del tema y dejar solo la del plugin SEO.' % (
                ' (%s)' % theme if theme else '')))
    if 'viewport' in page and not page.get('viewport'):
        issues.append(_issue('viewport_missing', 'medium', 'Sin meta viewport: la página no se adapta al móvil.',
                             'Revisar el tema: debe incluir <meta name="viewport" content="width=device-width">.'))
    title = page.get('title') or ''
    if not title:
        issues.append(_issue('title_missing', 'critical', 'Sin etiqueta <title>.', 'Definir título SEO.', True))
    elif len(title) < TITLE_MIN:
        issues.append(_issue('title_short', 'medium', 'Título corto (%s caracteres).' % len(title),
                             'Título de %s-%s caracteres con la keyword principal.' % (TITLE_MIN, TITLE_MAX), True))
    elif len(title) > TITLE_MAX:
        issues.append(_issue('title_long', 'low', 'Título largo (%s caracteres), Google lo cortará.' % len(title),
                             'Reducir a %s caracteres como máximo.' % TITLE_MAX, True))
    desc = page.get('meta_description') or ''
    if not desc:
        issues.append(_issue('desc_missing', 'high', 'Sin meta description.', 'Redactar meta description.', True))
    elif len(desc) < DESC_MIN or len(desc) > DESC_MAX:
        issues.append(_issue('desc_length', 'low', 'Meta description de %s caracteres.' % len(desc),
                             'Entre %s y %s caracteres.' % (DESC_MIN, DESC_MAX), True))
    issues += heading_rules(page.get('headings'))
    h1 = page.get('h1') or []
    if not h1:
        issues.append(_issue('h1_missing', 'medium', 'Sin H1.', 'Añadir un H1 descriptivo en el contenido.'))
    elif len(h1) > 1:
        issues.append(_issue('h1_multiple', 'low', '%s etiquetas H1.' % len(h1), 'Dejar un solo H1.'))
    if not page.get('canonical'):
        issues.append(_issue('canonical_missing', 'medium', 'Sin canonical.', 'Revisar el plugin SEO (Rank Math y Yoast lo añaden por defecto).'))
    elif not page['canonical'].startswith(('http://', 'https://')):
        issues.append(_issue('canonical_relative', 'medium', 'Canonical relativo: %s' % page['canonical'],
                             'Usar la URL completa con https://.'))
    elif page['canonical'].startswith('http://') and (page.get('final_url') or page.get('url', '')).startswith('https://'):
        issues.append(_issue('canonical_http', 'medium', 'El canonical apunta a la versión http://.',
                             'Cambiar la URL del sitio a https:// en Ajustes > Generales.'))
    elif page.get('canonical').rstrip('/') != (page.get('final_url') or page.get('url')).rstrip('/'):
        issues.append(_issue('canonical_other', 'low', 'Canonical apunta a otra URL: %s' % page['canonical'],
                             'Confirmar que es intencional.'))
    if page.get('word_count', 0) < THIN_CONTENT:
        issues.append(_issue('thin_content', 'medium', 'Contenido escaso (%s palabras).' % page.get('word_count', 0),
                             'Ampliar contenido útil y original.'))
    if page.get('img_missing_alt'):
        issues.append(_issue('img_alt', 'medium', '%s imágenes sin texto alternativo.' % len(page['img_missing_alt']),
                             'Describir cada imagen en su atributo alt.', True))
    if not page.get('og_image'):
        issues.append(_issue('og_image', 'low', 'Sin imagen Open Graph.', 'Poner una imagen destacada a la página, o una imagen para redes en la pestaña Social del plugin SEO.'))
    if page.get('response_ms', 0) > 2000:
        issues.append(_issue('slow_ttfb', 'medium', 'Respuesta lenta (%sms).' % page['response_ms'],
                             'Activar caché de página (LiteSpeed Cache / WP Rocket).'))
    if page.get('wp_type') == 'post':
        if 'has_author' in page and not page.get('has_author'):
            issues.append(_issue('author_missing', 'low', 'Artículo sin autor visible.',
                                 'Mostrar el autor con enlace a su biografía (E-E-A-T).'))
        if 'has_date' in page and not page.get('has_date'):
            issues.append(_issue('date_missing', 'low', 'Artículo sin fecha de publicación legible por Google.',
                                 'Mostrar la fecha y mantener el schema Article del plugin SEO.'))
    if page.get('internal_links', 0) < 3:
        issues.append(_issue('few_internal_links', 'low', 'Pocos enlaces internos.', 'Enlazar a páginas relacionadas.'))
    return issues


# Nombre genérico de cada problema, para resúmenes que agrupan varias páginas.
LABELS = {
    'http_status': 'URLs del sitemap que no responden 200', 'noindex': 'Páginas del sitemap con noindex',
    'title_missing': 'Páginas sin título', 'title_short': 'Títulos cortos', 'title_long': 'Títulos largos',
    'desc_missing': 'Páginas sin meta description', 'desc_length': 'Meta descriptions demasiado cortas o largas',
    'h1_missing': 'Páginas sin H1', 'h1_multiple': 'Páginas con varios H1', 'canonical_missing': 'Páginas sin canonical',
    'canonical_other': 'Canonical que apunta a otra URL', 'thin_content': 'Páginas con poco contenido',
    'img_alt': 'Imágenes sin texto alternativo', 'og_image': 'Páginas sin imagen Open Graph',
    'slow_ttfb': 'Páginas que responden lento', 'few_internal_links': 'Páginas con pocos enlaces internos',
    'soft_404': 'Páginas "no encontrada" que responden 200', 'nosnippet': 'Páginas con nosnippet',
    'meta_multiple': 'Varias etiquetas title o description', 'og_duplicate': 'Open Graph duplicado (tema + plugin SEO)', 'viewport_missing': 'Páginas sin viewport',
    'canonical_relative': 'Canonical relativo', 'canonical_http': 'Canonical en http://',
    'author_missing': 'Artículos sin autor', 'date_missing': 'Artículos sin fecha',
    'dup_title': 'Títulos repetidos', 'dup_desc': 'Meta descriptions repetidas', 'dup_h1': 'H1 repetidos',
    'canonical_to_noindex': 'Canonical hacia páginas con noindex',
    'hidden_ai_instructions': 'Texto oculto con órdenes para IA',
    'gsc_striking': 'Páginas cerca de la primera página de Google',
    'gsc_low_ctr': 'Páginas que aparecen en Google pero reciben pocos clics',
    'gsc_zero_clicks': 'Páginas que aparecen en Google sin ningún clic',
    'gsc_title_gap': 'Títulos que no usan las palabras con que la gente busca',
    'gsc_lead_gap': 'Primer párrafo que no responde a la búsqueda',
    'gsc_decay': 'Páginas que perdieron clics', 'gsc_cannibal': 'Páginas que compiten entre sí en Google',
    'heading_skip': 'Saltos de nivel en encabezados', 'heading_empty': 'Encabezados vacíos',
}


SEVERITY_WEIGHT = {'critical': 15, 'high': 8, 'medium': 3, 'low': 1}


def score(site_issues, page_issues_by_url):
    """Puntuación 0-100. Los issues de página se promedian por página."""
    penalty = sum(SEVERITY_WEIGHT[i['severity']] for i in site_issues)
    if page_issues_by_url:
        per_page = [sum(SEVERITY_WEIGHT[i['severity']] for i in iss) for iss in page_issues_by_url.values()]
        penalty += 2 * sum(per_page) / len(per_page)
    return max(0, round(100 - penalty))
