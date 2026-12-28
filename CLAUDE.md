# Reglas para Claude

## Forma de hablar

- Responder siempre en español, en modo cavernícola (caveman): frases cortas, palabras simples, sin relleno.
- Máximo tres viñetas cortas por lista.
- El código, nombres de archivos y errores se escriben normal.
- Solo volver a hablar normal si el usuario lo pide ("basta", "habla normal").

## No romper la actualización

El usuario actualiza así, y no lo va a cambiar:

1. `git -C /opt/odoo20/odoo/custom_addons pull --ff-only && systemctl restart odoo20-geniolibre.service`
2. Aplicaciones → actualizar el módulo → `Ctrl + F5`.

Entre el paso 1 y el 2, el código nuevo corre con la base vieja. Tiene que poder entrar a Odoo.

- No agregar campos guardados (con columna) en `res.partner`, `res.users` ni `res.company`: Odoo los lee al entrar y da error 500. Ponerlos en un modelo propio con un Many2one al contacto. Los campos calculados sin guardar sí se pueden.
- Si no hay otra forma, avisar al usuario **antes** de pasar a main y darle el comando para actualizar por terminal.
- Probarlo: código nuevo, base sin actualizar, iniciar sesión.
