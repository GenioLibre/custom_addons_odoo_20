import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Los permisos pasan a depender de "Tareas: Usuario". Para que nadie pierda
    acceso al actualizar, se añade a ese grupo a todos los usuarios internos que
    ya usan Proyectos. Después se puede ajustar desde Ajustes."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    task_group = env.ref('gl_geniolibre.group_project_task_user')
    project_users = env.ref('project.group_project_user').all_user_ids.filtered(lambda u: not u.share)
    new_users = project_users - task_group.all_user_ids
    if new_users:
        task_group.user_ids = [(4, user.id) for user in new_users]
    _logger.info("Añadidos %s usuarios de Proyectos al grupo Tareas: Usuario", len(new_users))
