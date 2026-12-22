# -*- coding: utf-8 -*-
"""Lectura de robots.txt según RFC 9309 y clasificación de bots por función.

Adaptado de everyinfra/seo-skills (Apache-2.0), scripts/robots_posture.py:
https://github.com/everyinfra/seo-skills
La idea clave: bloquear un bot de BÚSQUEDA saca al sitio de esos resultados (o de las respuestas
de IA); bloquear uno de ENTRENAMIENTO es una decisión legítima y no afecta a la visibilidad.
Revisar la tabla cuando cambien los bots oficiales (ver README > Mantenimiento de reglas).
"""
import re

# Buscadores clásicos: bloquearlos es crítico.
SEARCH_ENGINES = ['Googlebot', 'Bingbot']

# Bots de búsqueda / citación en IA: bloquearlos quita al sitio de las respuestas de IA.
AI_SEARCH_BOTS = ['OAI-SearchBot', 'Claude-SearchBot', 'PerplexityBot', 'DuckAssistBot', 'Applebot',
                  'meta-webindexer', 'MistralAI-Index']

# Bots que leen una página cuando un usuario se lo pide al asistente.
AI_USER_BOTS = ['ChatGPT-User', 'Claude-User', 'Perplexity-User', 'MistralAI-User']

# Bots de entrenamiento: bloquearlos es opcional.
AI_TRAINING_BOTS = ['GPTBot', 'ClaudeBot', 'anthropic-ai', 'Google-Extended', 'Applebot-Extended', 'CCBot',
                    'Bytespider', 'meta-externalagent', 'Amazonbot']

# Los que gestiona el plugin GL SEO Connector (debe coincidir con AI_BOTS del plugin PHP):
# True = entrenamiento. La comprobación de "política aplicada" solo mira estos.
PLUGIN_MANAGED = {
    'GPTBot': True, 'OAI-SearchBot': False, 'ChatGPT-User': False, 'ClaudeBot': True, 'anthropic-ai': True,
    'Claude-SearchBot': False, 'Claude-User': False, 'Google-Extended': True, 'Applebot-Extended': True,
    'PerplexityBot': False, 'Perplexity-User': False, 'CCBot': True, 'Bytespider': True,
    'meta-externalagent': True,
}


def parse(text):
    """robots.txt -> lista de grupos {'agents': [...], 'rules': [(allow, path)]}. RFC 9309 sección 2.2."""
    groups, current, last_was_agent = [], None, False
    for raw in (text or '').splitlines():
        line = raw.split('#', 1)[0].strip()
        if ':' not in line:
            continue
        key, value = line.split(':', 1)
        key, value = key.strip().lower(), value.strip()
        if key == 'user-agent':
            if not last_was_agent:
                current = {'agents': [], 'rules': []}
                groups.append(current)
            current['agents'].append(value.lower())
            last_was_agent = True
        elif key in ('allow', 'disallow'):
            last_was_agent = False
            if current is None:
                continue
            if key == 'disallow' and not value:
                continue  # "Disallow:" vacío = permitir todo
            current['rules'].append((key == 'allow', value))
    return groups


def _rules_for(groups, bot):
    """Reglas que aplican a un bot: los grupos que lo nombran (se combinan); si ninguno, los de '*'."""
    token = bot.lower()
    named = [g for g in groups if any(a != '*' and a == token for a in g['agents'])]
    chosen = named or [g for g in groups if '*' in g['agents']]
    rules = []
    for g in chosen:
        rules += g['rules']
    return rules


def _pattern(path):
    regex = re.escape(path).replace(r'\*', '.*')
    if regex.endswith(r'\$'):
        regex = regex[:-2] + '$'
    return re.compile(regex)


def is_allowed(groups, bot, path='/'):
    """La regla más larga que coincide gana; a igual longitud gana Allow (RFC 9309 2.2.2)."""
    best = None
    for allow, rule_path in _rules_for(groups, bot):
        if _pattern(rule_path).match(path):
            key = (len(rule_path), allow)
            if best is None or key > best:
                best = key
    return True if best is None else best[1]


def posture(text, path='/'):
    """Resumen de qué bots pueden entrar en ``path``."""
    groups = parse(text)

    def blocked(bots):
        return [b for b in bots if not is_allowed(groups, b, path)]
    return {
        'blocked_search_engines': blocked(SEARCH_ENGINES),
        'blocked_ai_search': blocked(AI_SEARCH_BOTS),
        'blocked_ai_user': blocked(AI_USER_BOTS),
        'blocked_ai_training': blocked(AI_TRAINING_BOTS),
        'blocks_all': not is_allowed(groups, 'gl-seo-generic-bot', path),
        'managed_state': {b: is_allowed(groups, b, path) for b in PLUGIN_MANAGED},
    }


def policy_mismatch(managed_state, policy):
    """Bots del plugin cuyo estado real no coincide con la política elegida en Odoo."""
    if not managed_state or policy in (None, False, 'unmanaged'):
        return []
    wrong = []
    for bot, is_training in PLUGIN_MANAGED.items():
        want_allowed = policy == 'allow_all' or (policy == 'allow_search' and not is_training)
        if managed_state.get(bot, True) != want_allowed:
            wrong.append(bot)
    return wrong
