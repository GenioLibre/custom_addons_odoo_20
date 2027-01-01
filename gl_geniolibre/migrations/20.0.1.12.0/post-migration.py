import json
import logging
from datetime import datetime

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Un registro por cliente: el más reciente reúne lo guardado de los demás meses. Los otros se archivan."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    Report = env['gl.social.reports']
    cr.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'gl_social_reports'")
    columns = {row[0] for row in cr.fetchall()}
    extra = ", ".join(name if name in columns else f"0 AS {name}" for name in ('incomplete', 'auto_tries'))
    cr.execute(f"""
        SELECT id, partner_id, month, active, date_start, date_end, generated_at, extras_json, notes, {extra}
          FROM gl_social_reports WHERE partner_id IS NOT NULL
      ORDER BY partner_id, (active IS TRUE) DESC, (month IS NOT NULL) DESC, date_end DESC NULLS LAST, id DESC
    """)
    partners = {}
    for row in cr.dictfetchall():
        partners.setdefault(row['partner_id'], []).append(row)
    for rows in partners.values():
        merged = {}
        # Del más antiguo al más nuevo: si dos tienen el mismo período, vale lo último que se pidió.
        for row in sorted(rows, key=lambda r: (r['generated_at'] or datetime.min, r['id'])):
            try:
                periods = json.loads(row['extras_json'] or '{}')
            except ValueError:
                periods = {}
            for key, state in periods.items():
                if row['generated_at']:
                    state.setdefault('obtained_at', row['generated_at'].strftime('%Y-%m-%d %H:%M:%S'))
                if row['date_start'] and key.startswith(str(row['date_start'])):
                    state.setdefault('problems', [
                        'La última vez quedó incompleto.'] if row['incomplete'] else [])
                    state.setdefault('tries', row['auto_tries'] or 0)
                merged[key] = {**merged.get(key, {}), **state}
        keep, others = rows[0], rows[1:]
        Report.browse([row['id'] for row in others if row['active']]).write({'active': False})
        if merged:
            report = Report.browse(keep['id'])
            report.extras_json = json.dumps(merged, ensure_ascii=False)
            if keep['month']:
                with cr.savepoint():
                    report._rebuild()
    _logger.info("Métricas Sociales: %s clientes, un registro cada uno", len(partners))
