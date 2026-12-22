# -*- coding: utf-8 -*-


def migrate(cr, version):
    """Lo ya guardado no trae el corte orgánico/pagado ni imágenes: se marca "sin dato"
    y como antiguo, para que la próxima consulta lo complete sin borrar nada."""
    cr.execute("""
        UPDATE gl_social_daily
           SET unavailable = CONCAT_WS(',', NULLIF(unavailable, ''), 'views_paid'),
               views_organic = 0, fetched_at = date
         WHERE COALESCE(unavailable, '') NOT LIKE '%views_paid%'
    """)
    cr.execute("UPDATE gl_social_post SET fetched_at = published_at")
