# -*- coding: utf-8 -*-
"""De dónde salen las reglas adaptadas y cómo saber si el proyecto original cambió.

Las reglas de Search Console, robots.txt, soft 404, duplicados, E-E-A-T y las listas de los prompts se
adaptaron de everyinfra/seo-skills (Apache-2.0). El módulo NO depende de ese código: es una copia propia.
Para saber si hay que revisar algo, se pregunta a la API pública de GitHub qué archivos de origen
cambiaron desde la versión que se usó (UPSTREAM_COMMIT).

Al revisar y actualizar las reglas: cambiar UPSTREAM_COMMIT y UPSTREAM_DATE por la versión revisada.
"""
from datetime import datetime

import requests

UPSTREAM_REPO = 'everyinfra/seo-skills'
UPSTREAM_BRANCH = 'main'
UPSTREAM_COMMIT = 'c8395223017149886d3af1f6855005745abe1882'
UPSTREAM_DATE = '2026-12-22T07:30:36+00:00'   # fecha del commit revisado
RULES_REVIEWED = '2026-12-22'                 # fecha en que se adaptaron/revisaron las reglas en gl_seo

# Archivo de origen -> qué parte de gl_seo hay que revisar si cambia.
TRACKED = {
    'skills/seo-suite/scripts/gsc_mining.py':
        'services/gsc_insights.py (cerca del top, CTR bajo, canibalización, caída de clics)',
    'skills/seo-suite/scripts/question_align.py':
        'services/gsc_insights.py (palabras de la búsqueda en título y primer párrafo)',
    'skills/seo-suite/scripts/robots_posture.py':
        'services/robots_policy.py (lista de bots) y AI_BOTS del plugin de WordPress',
    'skills/seo-suite/references/technical/ai-crawler-policy.md':
        'services/robots_policy.py (lista de bots) y AI_BOTS del plugin de WordPress',
    'skills/seo-suite/scripts/site_crawl.py':
        'services/crawler.py (soft 404) y services/rules.py (duplicados, canonical)',
    'skills/seo-suite/scripts/site_audit.py':
        'services/rules.py y services/crawler.py (reglas por página, texto oculto)',
    'skills/seo-suite/references/technical/audit-rules/eeat.md':
        'services/rules.py (páginas de confianza, autor y fecha)',
    'skills/seo-suite/references/technical/deprecated-signals.md':
        'services/ai_client.py (DEPRECATED_SIGNALS: señales que Google ya no usa)',
    'skills/seo-suite/scripts/text_metrics.py':
        'services/ai_client.py (SLOP_TERMS: expresiones genéricas)',
}

API = 'https://api.github.com/repos/%s' % UPSTREAM_REPO
HEADERS = {'Accept': 'application/vnd.github+json', 'User-Agent': 'gl-seo-odoo'}


STATUS = {'modified': 'modificado', 'removed': 'eliminado', 'renamed': 'renombrado', 'added': 'nuevo'}


class RulesSourceError(Exception):
    pass


def version_label():
    return '%s @ %s (%s), revisadas el %s' % (UPSTREAM_REPO, UPSTREAM_COMMIT[:7], UPSTREAM_DATE[:10],
                                              RULES_REVIEWED)


def _get(url, params=None, timeout=20, token=None):
    headers = dict(HEADERS, Authorization='Bearer %s' % token) if token else HEADERS
    try:
        resp = requests.get(url, params=params, headers=headers, timeout=timeout)
    except requests.RequestException as e:
        raise RulesSourceError('No se pudo conectar con GitHub: %s' % e)
    if resp.status_code in (403, 429) and resp.headers.get('X-RateLimit-Remaining') == '0':
        reset = resp.headers.get('X-RateLimit-Reset')
        when = ''
        if reset and reset.isdigit():
            mins = max(1, int((int(reset) - datetime.now().timestamp()) // 60) + 1)
            when = ' Vuelve a intentarlo en unos %s min.' % mins
        raise RulesSourceError('GitHub limitó las consultas desde la IP de este servidor (60 por hora sin '
                               'cuenta, compartidas con otros programas del servidor).%s Para evitarlo, pon un token de GitHub '
                               'en Ajustes > SEO > Reglas SEO (5000 por hora).' % when)
    if resp.status_code == 401:
        raise RulesSourceError('El token de GitHub no es válido o caducó. Revísalo en Ajustes > SEO > Reglas SEO.')
    if resp.status_code >= 400:
        try:
            msg = resp.json().get('message') or resp.text[:200]
        except ValueError:
            msg = resp.text[:200]
        raise RulesSourceError('GitHub HTTP %s: %s' % (resp.status_code, msg))
    return resp.json()


def check_updates(token=None):
    """Compara la versión usada con la rama principal del proyecto original, en UNA sola consulta.

    Devuelve {'latest_date', 'latest_sha', 'ahead', 'changed': [{'path', 'review', 'status', 'url'}],
              'compare_url'}.
    """
    data = _get('%s/compare/%s...%s' % (API, UPSTREAM_COMMIT, UPSTREAM_BRANCH), token=token)
    commits = data.get('commits') or []
    if commits:
        last = commits[-1]
        latest_sha = last.get('sha') or ''
        latest_date = ((last.get('commit') or {}).get('committer') or {}).get('date', '')
    else:
        latest_sha, latest_date = UPSTREAM_COMMIT, UPSTREAM_DATE
    files = {}
    for f in data.get('files') or []:
        files[f.get('filename')] = f.get('status') or 'modified'
        if f.get('previous_filename'):
            files[f['previous_filename']] = 'renamed'
    changed = [{'path': path, 'review': review, 'status': files[path],
                'url': 'https://github.com/%s/commits/%s/%s' % (UPSTREAM_REPO, UPSTREAM_BRANCH, path)}
               for path, review in TRACKED.items() if path in files]
    return {
        'latest_sha': latest_sha[:7],
        'latest_date': latest_date[:10],
        'ahead': data.get('ahead_by') or 0,
        'changed': changed,
        'compare_url': 'https://github.com/%s/compare/%s...%s' % (UPSTREAM_REPO, UPSTREAM_COMMIT[:12],
                                                                  UPSTREAM_BRANCH),
    }


def format_report(res):
    lines = ['Proyecto original: última versión %s (%s), %s cambio(s) desde la nuestra.' % (
        res['latest_sha'], res['latest_date'], res.get('ahead', 0))]
    if not res['changed']:
        lines.append('Ningún archivo de los que salen nuestras reglas cambió: no hay nada que revisar.')
    else:
        lines.append('Cambiaron %d archivo(s) de los que salen nuestras reglas:' % len(res['changed']))
        for c in res['changed']:
            lines.append('- %s (%s)\n  Revisar en gl_seo: %s\n  %s' % (
                c['path'].split('/')[-1], STATUS.get(c['status'], c['status']), c['review'], c['url']))
        lines.append('Comparación completa: %s' % res['compare_url'])
    return '\n'.join(lines)
