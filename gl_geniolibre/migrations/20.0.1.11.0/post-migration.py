# -*- coding: utf-8 -*-


def migrate(cr, version):
    """Los resúmenes que ya cubrían un mes entero pasan a ser de ese mes. Sus datos no cambian."""
    cr.execute("""
        UPDATE gl_social_reports
           SET month = to_char(date_start, 'YYYY-MM'),
               compare_month = to_char(date_start - 1, 'YYYY-MM')
         WHERE month IS NULL
           AND date_start = date_trunc('month', date_start)::date
           AND date_end = (date_trunc('month', date_start) + interval '1 month - 1 day')::date
    """)
