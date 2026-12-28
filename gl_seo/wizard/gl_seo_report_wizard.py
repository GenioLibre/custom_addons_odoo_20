# -*- coding: utf-8 -*-
"""Reporte PDF de lo que se hizo en una web y cómo le afectó, entre dos fechas (por defecto, el mes en curso)."""
import re
from datetime import datetime, time

from odoo import api, fields, models
from odoo.exceptions import UserError

from ..services import rules

MAX_ROWS = 80
# Nombres para el cliente (el reporte se le entrega a él).
MONTHS = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre', 'octubre',
          'noviembre', 'diciembre']
SEVERITY_COLOR = {'critical': '#d93025', 'high': '#f29900', 'medium': '#fbbc04', 'low': '#9aa0a6'}
CLIENT_TYPES = {
    'post_meta': 'Título y descripción en Google',
    'image_alt': 'Descripción de imagen',
    'robots': 'Reglas para buscadores',
    'llms': 'Guía para buscadores de IA',
    'noindex': 'Página técnica fuera de Google',
}


class GlSeoReportWizard(models.TransientModel):
    _name = 'gl.seo.report.wizard'
    _description = 'GL SEO: reporte de la web'

    website_id = fields.Many2one('gl.seo.website', string='Web', required=True)
    date_from = fields.Date(string='Desde', required=True,
                            default=lambda self: fields.Date.context_today(self).replace(day=1))
    date_to = fields.Date(string='Hasta', required=True, default=fields.Date.context_today)

    def action_print(self):
        self.ensure_one()
        if self.date_from > self.date_to:
            raise UserError(self.env._('La fecha "Desde" debe ser anterior a "Hasta".'))
        return self.env.ref('gl_seo.action_report_gl_seo_website').report_action(self)

    # ------------------------------------------------------------ datos
    def _period(self):
        return (datetime.combine(self.date_from, time.min), datetime.combine(self.date_to, time.max))

    @staticmethod
    def _delta(start, end, lower_is_better=False):
        """Texto y color de la variación entre dos valores."""
        if start is None or start is False or end is None or end is False:  # 0 sí es un valor
            return {'text': '—', 'cls': ''}
        diff = end - start
        if not diff:
            return {'text': '=', 'cls': ''}
        good = diff < 0 if lower_is_better else diff > 0
        if start:
            text = '%+.0f%%' % (100.0 * diff / abs(start))
        else:
            text = '%+g' % round(diff, 1)
        return {'text': text, 'cls': 'text-success' if good else 'text-danger'}

    def _metric_rows(self):
        """Métricas al inicio (la última antes o en el día de inicio; si no hay, la primera del periodo) y al final."""
        Metric = self.env['gl.seo.metric']
        site = self.website_id
        start = Metric.search([('website_id', '=', site.id), ('date', '<=', self.date_from)], order='date desc', limit=1) \
            or Metric.search([('website_id', '=', site.id), ('date', '>=', self.date_from),
                              ('date', '<=', self.date_to)], order='date asc', limit=1)
        end = Metric.search([('website_id', '=', site.id), ('date', '<=', self.date_to)], order='date desc', limit=1)
        _ = self.env._
        spec = [
            (_('Clics en Google (28 días)'), 'clicks', False, '%d'),
            (_('Impresiones en Google (28 días)'), 'impressions', False, '%d'),
            (_('CTR'), 'ctr', False, '%.2f%%'),
            (_('Posición media en Google'), 'position', True, '%.1f'),
            (_('Sesiones orgánicas (GA4)'), 'organic_sessions', False, '%d'),
            (_('Eventos clave orgánicos (GA4)'), 'organic_conversions', False, '%d'),
            (_('PageSpeed móvil (0-100)'), 'psi_performance', False, '%d'),
            (_('LCP (ms)'), 'lcp_ms', True, '%d'),
        ]
        rows = []
        for label, fname, lower, fmt in spec:
            a = start[fname] if start else None
            b = end[fname] if end else None
            if fname == 'ctr':
                a = a * 100 if start else None
                b = b * 100 if end else None
            if not a and not b:
                continue  # sin datos de esa fuente: no se muestra
            a = a if start else None
            b = b if end else None
            rows.append({'label': label, 'key': fname, 'start': fmt % a if a is not None else '—',
                         'end': fmt % b if b is not None else '—',
                         'delta': self._delta(a, b, lower)})
        return {'rows': rows, 'start_date': start.date if start else False, 'end_date': end.date if end else False,
                'same': bool(start and end and start == end)}

    def _audits(self):
        Audit = self.env['gl.seo.audit']
        site = self.website_id
        date_from, date_to = self._period()
        dom = [('website_id', '=', site.id), ('state', '=', 'done')]
        start = Audit.search(dom + [('date', '<=', date_from)], order='date desc', limit=1) \
            or Audit.search(dom + [('date', '>=', date_from), ('date', '<=', date_to)], order='date asc', limit=1)
        end = Audit.search(dom + [('date', '<=', date_to)], order='date desc', limit=1)
        count = Audit.search_count(dom + [('date', '>=', date_from), ('date', '<=', date_to)])
        return {'start': start, 'end': end, 'count': count,
                'score': self._delta(start.score if start else None, end.score if end else None),
                'critical': self._delta(start.critical_count if start else None,
                                        end.critical_count if end else None, True),
                'high': self._delta(start.high_count if start else None, end.high_count if end else None, True)}

    def _changes(self):
        Proposal = self.env['gl.seo.proposal']
        date_from, date_to = self._period()
        applied = Proposal.search([('website_id', '=', self.website_id.id), ('state', 'in', ('applied', 'reverted')),
                                   ('applied_date', '>=', date_from), ('applied_date', '<=', date_to)],
                                  order='applied_date asc')
        types = CLIENT_TYPES
        by_type = {}
        for p in applied.filtered(lambda p: p.state == 'applied'):
            by_type[types.get(p.proposal_type, p.proposal_type)] = by_type.get(
                types.get(p.proposal_type, p.proposal_type), 0) + 1
        measured = applied.filtered(lambda p: p.state == 'applied' and p.impact_measured)
        rows = []
        for p in applied[:MAX_ROWS]:
            if p.proposal_type == 'post_meta':
                change = p.new_seo_title or ''
            elif p.proposal_type == 'image_alt':
                change = p.new_alt or ''
            elif p.proposal_type == 'robots':
                change = self.env._('Política de bots de IA y reglas')
            elif p.proposal_type == 'noindex':
                change = self.env._('Fuera de Google (página técnica)')
            else:
                change = self.env._('Archivo para buscadores de IA')
            rows.append({'date': p.applied_date, 'type': types.get(p.proposal_type, p.proposal_type),
                         'target': (p.page_id.url or p.target_url or '').replace(self.website_id.url or '', '') or '/',
                         'change': change[:110], 'reverted': p.state == 'reverted',
                         'impact': ('%+d' % p.clicks_delta) if p.impact_measured else ''})
        return {'total': len(applied.filtered(lambda p: p.state == 'applied')),
                'reverted': len(applied.filtered(lambda p: p.state == 'reverted')),
                'by_type': sorted(by_type.items(), key=lambda kv: -kv[1]), 'rows': rows,
                'more': max(0, len(applied) - MAX_ROWS),
                'measured': len(measured), 'clicks_gain': sum(measured.mapped('clicks_delta'))}

    def _status_lines(self, audit, limit=7):
        """Estado actual en lenguaje simple: problemas de la última auditoría agrupados (reglas y Search
        Console; el análisis IA es interno y usa términos técnicos)."""
        groups = {}
        for issue in audit.issue_ids.filtered(lambda i: i.source in ('rules', 'gsc')):
            g = groups.setdefault(issue.code, {'sev': issue.severity, 'pages': set(), 'site': False,
                                               'msg': issue.message})
            if issue.page_id:
                g['pages'].add(issue.page_id.id)
            else:
                g['site'] = True
        top = sorted(groups.items(), key=lambda kv: (-rules.SEVERITY_WEIGHT.get(kv[1]['sev'], 0),
                                                      -len(kv[1]['pages'])))[:limit]
        lines = []
        for code, g in top:
            n = len(g['pages'])
            lines.append({
                'text': g['msg'] if not n else rules.LABELS.get(code, g['msg']),  # sin páginas: problema de la web
                'pages': n, 'color': SEVERITY_COLOR.get(g['sev'], '#9aa0a6'),
                'opportunity': code.startswith('gsc_'),
            })
        return lines

    def _kpis(self):
        """Tarjetas del resumen: puntuación y problemas (auditorías) + métricas de Google/GA4/PageSpeed."""
        a, m = self._audits(), self._metric_rows()
        cards = []
        if a['end']:
            start = a['start']
            cards.append({'label': self.env._('Puntuación SEO'), 'end': '%s/100' % a['end'].score,
                          'start': '%s/100' % start.score if start else '—', 'delta': a['score']})
            cards.append({'label': self.env._('Problemas importantes'),
                          'end': str(a['end'].critical_count + a['end'].high_count),
                          'start': str(start.critical_count + start.high_count) if start else '—',
                          'delta': self._delta(start.critical_count + start.high_count if start else None,
                                               a['end'].critical_count + a['end'].high_count, True)})
        cards += m['rows']
        if not cards:
            return []
        rows = -(-len(cards) // 5)        # filas necesarias con hasta 5 por fila
        per = -(-len(cards) // rows)      # repartir parejo: 9 → 5 + 4, 8 → 4 + 4
        return [cards[i:i + per] for i in range(0, len(cards), per)]

    def _client_logo(self):
        """Logo del cliente: el contacto elegido en la web o, si no hay, el contacto cuya web coincide."""
        site = self.website_id
        partner = site.partner_id
        if not partner and site.url:
            host = re.sub(r'^https?://(www\.)?', '', site.url).split('/')[0]
            if host:
                partner = self.env['res.partner'].search(
                    [('website', 'ilike', host), ('image_1024', '!=', False)], order='is_company desc', limit=1)
        if partner and not partner.image_1024 and partner.commercial_partner_id.image_1024:
            partner = partner.commercial_partner_id
        return partner.image_1024 or False

    @api.model
    def _long_date(self, value):
        d = fields.Date.to_date(value)
        return '%s de %s de %s' % (d.day, MONTHS[d.month - 1], d.year) if d else ''

    def _pending(self):
        Proposal = self.env['gl.seo.proposal']
        return Proposal.search_count([('website_id', '=', self.website_id.id), ('state', '=', 'proposed')])

    @api.model
    def _fmt_date(self, value):
        return fields.Date.to_date(value).strftime('%d/%m/%Y') if value else '—'
