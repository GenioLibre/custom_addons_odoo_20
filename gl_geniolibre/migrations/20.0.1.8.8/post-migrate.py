# -*- coding: utf-8 -*-


def migrate(cr, version):
    """«Volver» dejaba en Ideas planes que ya tenían propuestas: pasan a Reunión con Cliente."""
    cr.execute("""
        UPDATE gl_contenido_flujo f SET etapa = 'reunion'
         WHERE etapa = 'ideas'
           AND EXISTS (SELECT 1 FROM gl_contenido_propuesta p WHERE p.flujo_id = f.id)
    """)
