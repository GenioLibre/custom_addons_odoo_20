# -*- coding: utf-8 -*-
"""Reglas SEO deterministas (sin IA). Cada regla devuelve issues:

{'code', 'severity' (critical|high|medium|low), 'message', 'recommendation', 'fixable'}
``fixable`` = el módulo puede generar una propuesta automática para ese issue.
"""

import re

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
                       'No indexar: en Yoast "Permitir que los motores de búsqueda muestren esta página" = No.'
                       if can_fix else 'Desactivar este tipo de archivo en Yoast > Ajustes > "Mostrar en resultados".',
                       can_fix)]
    return [_issue('technical_in_sitemap', 'low', 'Página técnica con noindex pero incluida en el sitemap (%s).' % reason,
                   'Marcarla como "No indexar" en Yoast la saca del sitemap.' if can_fix
                   else 'Desactivar este tipo de archivo en Yoast > Ajustes > "Mostrar en resultados".', can_fix)]


def site_rules(site):
    issues = []
    if not site.get('http_redirects_to_https'):
        issues.append(_issue('https_redirect', 'high', 'HTTP no redirige con 301 a HTTPS.',
                             'Forzar HTTPS con redirección 301 (cPanel > Dominios > Force HTTPS).'))
    if not site.get('robots_exists'):
        issues.append(_issue('robots_missing', 'medium', 'No existe robots.txt.',
                             'Publicar robots.txt con la ruta del sitemap.', fixable=True))
    if site.get('robots_blocks_all'):
        issues.append(_issue('robots_blocks_all', 'critical', 'robots.txt bloquea todo el sitio (Disallow: /).',
                             'Revisar Ajustes > Lectura en WordPress y robots.txt.'))
    if site.get('robots_exists') and not site.get('robots_sitemaps'):
        issues.append(_issue('robots_no_sitemap', 'low', 'robots.txt no declara el sitemap.',
                             'Añadir línea "Sitemap: <url>".', fixable=True))
    if not site.get('sitemap_url'):
        issues.append(_issue('sitemap_missing', 'high', 'No se encontró sitemap XML.',
                             'Activar sitemaps XML en Yoast SEO.'))
    if not site.get('llms_exists'):
        issues.append(_issue('llms_missing', 'low', 'No existe /llms.txt (guía para buscadores con IA).',
                             'Publicar llms.txt con la descripción del negocio y páginas clave.', fixable=True))
    if not site.get('ai_bots_mentioned'):
        issues.append(_issue('ai_policy_missing', 'low', 'robots.txt no define política para bots de IA.',
                             'Definir explícitamente qué bots de IA se permiten o bloquean.', fixable=True))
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
                                 'Completar Yoast > Apariencia del buscador > Organización, o añadir LocalBusiness.'))
    if site.get('gtm_tags') is not None:
        types = {t.get('type') for t in site['gtm_tags']}
        if not types & {'gaawc', 'googtag', 'gaawe'}:
            issues.append(_issue('gtm_no_ga4', 'medium', 'El contenedor GTM publicado no tiene etiqueta de GA4.',
                                 'Añadir la etiqueta de Google (GA4) en Tag Manager.'))
    return issues


def page_rules(page):
    issues = []
    status = page.get('status_code')
    if status != 200:
        issues.append(_issue('http_status', 'critical' if status in (0, 404, 500) else 'medium',
                             'La URL del sitemap responde %s.' % status,
                             'Quitar del sitemap o corregir/redirigir la URL.'))
        return issues
    if 'noindex' in (page.get('meta_robots') or '').lower():
        issues.append(_issue('noindex', 'high', 'Página en el sitemap con meta robots noindex.',
                             'Quitar noindex en Yoast o sacar la URL del sitemap.'))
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
    h1 = page.get('h1') or []
    if not h1:
        issues.append(_issue('h1_missing', 'medium', 'Sin H1.', 'Añadir un H1 descriptivo en el contenido.'))
    elif len(h1) > 1:
        issues.append(_issue('h1_multiple', 'low', '%s etiquetas H1.' % len(h1), 'Dejar un solo H1.'))
    if not page.get('canonical'):
        issues.append(_issue('canonical_missing', 'medium', 'Sin canonical.', 'Revisar Yoast (lo añade por defecto).'))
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
        issues.append(_issue('og_image', 'low', 'Sin imagen Open Graph.', 'Definir imagen destacada / social en Yoast.'))
    if page.get('response_ms', 0) > 2000:
        issues.append(_issue('slow_ttfb', 'medium', 'Respuesta lenta (%sms).' % page['response_ms'],
                             'Activar caché de página (LiteSpeed Cache / WP Rocket).'))
    if page.get('internal_links', 0) < 3:
        issues.append(_issue('few_internal_links', 'low', 'Pocos enlaces internos.', 'Enlazar a páginas relacionadas.'))
    return issues


SEVERITY_WEIGHT = {'critical': 15, 'high': 8, 'medium': 3, 'low': 1}


def score(site_issues, page_issues_by_url):
    """Puntuación 0-100. Los issues de página se promedian por página."""
    penalty = sum(SEVERITY_WEIGHT[i['severity']] for i in site_issues)
    if page_issues_by_url:
        per_page = [sum(SEVERITY_WEIGHT[i['severity']] for i in iss) for iss in page_issues_by_url.values()]
        penalty += 2 * sum(per_page) / len(per_page)
    return max(0, round(100 - penalty))
