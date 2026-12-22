# -*- coding: utf-8 -*-
"""De dónde salen las reglas adaptadas y cómo saber si el proyecto original cambió.

Las reglas de Search Console, robots.txt, soft 404, duplicados, E-E-A-T y las listas de los prompts se
adaptaron de everyinfra/seo-skills (Apache-2.0). El módulo NO depende de ese código: es una copia propia.
Para saber si hay que revisar algo, se pregunta a la API pública de GitHub qué archivos de origen
cambiaron desde la versión que se usó (UPSTREAM_COMMIT).

Al revisar y actualizar las reglas: cambiar UPSTREAM_COMMIT y UPSTREAM_DATE por la versión revisada.
"""
from datetime import datetime, timedelta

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


class RulesSourceError(Exception):
    pass


def version_label():
    return '%s @ %s (%s), revisadas el %s' % (UPSTREAM_REPO, UPSTREAM_COMMIT[:7], UPSTREAM_DATE[:10],
                                              RULES_REVIEWED)


def _get(url, params=None, timeout=20):
    try:
        resp = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
    except requests.RequestException as e:
        raise RulesSourceError('No se pudo conectar con GitHub: %s' % e)
    if resp.status_code in (403, 429):
        raise RulesSourceError('GitHub limitó las consultas (60 por hora sin cuenta). Inténtalo más tarde.')
    if resp.status_code >= 400:
        raise RulesSourceError('GitHub HTTP %s: %s' % (resp.status_code, resp.text[:200]))
    return resp.json()


def check_updates():
    """Compara la versión usada con la rama principal del proyecto original.

    Devuelve {'latest_date', 'latest_sha', 'changed': [{'path', 'review', 'date', 'message', 'url'}],
              'compare_url'}.
    """
    head = _get('%s/commits/%s' % (API, UPSTREAM_BRANCH))
    since = (datetime.fromisoformat(UPSTREAM_DATE) + timedelta(seconds=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
    changed = []
    for path, review in TRACKED.items():
        commits = _get('%s/commits' % API, params={'path': path, 'since': since, 'sha': UPSTREAM_BRANCH,
                                                   'per_page': 5})
        commits = [c for c in commits if c.get('sha') != UPSTREAM_COMMIT]
        if commits:
            last = commits[0]
            changed.append({
                'path': path, 'review': review, 'count': len(commits),
                'date': ((last.get('commit') or {}).get('committer') or {}).get('date', '')[:10],
                'message': ((last.get('commit') or {}).get('message') or '').splitlines()[0][:120],
                'url': 'https://github.com/%s/commits/%s/%s' % (UPSTREAM_REPO, UPSTREAM_BRANCH, path),
            })
    return {
        'latest_sha': (head.get('sha') or '')[:7],
        'latest_date': ((head.get('commit') or {}).get('committer') or {}).get('date', '')[:10],
        'changed': changed,
        'compare_url': 'https://github.com/%s/compare/%s...%s' % (UPSTREAM_REPO, UPSTREAM_COMMIT[:12],
                                                                  UPSTREAM_BRANCH),
    }


def format_report(res):
    lines = ['Proyecto original: última versión %s (%s).' % (res['latest_sha'], res['latest_date'])]
    if not res['changed']:
        lines.append('Ningún archivo de los que salen nuestras reglas cambió: no hay nada que revisar.')
    else:
        lines.append('Cambiaron %d archivo(s) de los que salen nuestras reglas:' % len(res['changed']))
        for c in res['changed']:
            lines.append('- %s (%s, %d cambio(s): "%s")\n  Revisar en gl_seo: %s\n  %s' % (
                c['path'].split('/')[-1], c['date'], c['count'], c['message'], c['review'], c['url']))
        lines.append('Comparación completa: %s' % res['compare_url'])
    return '\n'.join(lines)
