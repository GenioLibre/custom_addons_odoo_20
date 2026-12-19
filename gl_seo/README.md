# GenioLibre – Odoo SEO (`gl_seo`)

Auditoría SEO periódica para webs WordPress, con IA (ChatGPT u otra API OpenAI-compatible)
y propuestas de cambio que se aprueban, aplican y revierten desde Odoo.

## Cómo funciona

```
Alta manual de cada web (URL + plugin + Application Password) ──► gl.seo.website
                                                                │
Cron horario (webs con "Próxima auditoría" vencida):            ▼
  1. Rastreo (sitemap Yoast, robots.txt, llms.txt, on-page)   sin IA
  2. Google: Search Console, GA4, Tag Manager, PageSpeed       solo lectura
  3. Reglas SEO deterministas -> problemas + puntuación         sin IA
  4. IA redacta propuestas SOLO donde hay problemas            pocos tokens
       · títulos / metas Yoast (top N páginas por impresiones)
       · alt de imágenes (con modelo de visión opcional)
       · llms.txt
     robots.txt / política de bots IA                          sin IA
  5. Resumen de la auditoría                                    1 llamada
Propuesta ──► Aprobar ──► Aplicar en WordPress ──► (Revertir) ──► Impacto a 28 días
```

## Instalación

1. `pip install -r requirements.txt` en el virtualenv de Odoo 20 (`requests`, `google-auth`).
2. Actualizar la lista de aplicaciones e instalar **GenioLibre - Odoo SEO**.
3. Dar el grupo **SEO: Administrador** a quien configure; **SEO: Usuario** a quien solo revise y apruebe.

## Configuración

### 1. Plugin en cada WordPress
1. *SEO > Configuración > Ajustes > Plugin WordPress* > **Descargar Plugin** e instalar el zip
   (Plugins > Añadir nuevo > Subir plugin) o subir la carpeta `wordpress/gl-seo-connector/` a `wp-content/plugins/` desde WP Toolkit / cPanel.
2. Crear un usuario administrador técnico (ej. `odoo-seo`) y en su perfil una
   **Contraseña de aplicación**.
3. En Odoo, *SEO > Webs > Nuevo*: nombre, URL (con `https://`), usuario y contraseña de aplicación.
4. **Probar conexión WordPress**.

> Si da 401 con credenciales correctas, el hosting está quitando la cabecera
> Authorization. Añadir al `.htaccess`:
> `SetEnvIf Authorization "(.*)" HTTP_AUTHORIZATION=$1`

> Si existe un `robots.txt` o `llms.txt` **físico** en la raíz, WordPress no puede
> servir el gestionado por el plugin: hay que borrarlo.

### 2. Google (solo lectura)
1. Google Cloud: crear proyecto, habilitar *Search Console API*, *Google Analytics Data API*,
   *Tag Manager API* y *PageSpeed Insights API*.
2. Crear una **cuenta de servicio** y descargar su JSON; pegarlo en *SEO > Configuración > Ajustes*.
3. Añadir el email de la cuenta de servicio como:
   * Search Console: usuario **Restringido** en cada propiedad.
   * GA4: **Lector** en cada propiedad.
   * Tag Manager: permiso **Lectura** en cada contenedor.
4. Crear una API key para PageSpeed Insights.
5. En cada web: propiedad GSC (`sc-domain:dominio.com`), ID GA4 y IDs de GTM.

### 3. IA
Cualquier API OpenAI-compatible. Vacío = sin IA (solo reglas).
* **ChatGPT**: endpoint `https://api.openai.com` + API key de OpenAI.
* **Ollama** / **vLLM** (local): `http://IP:11434` / `http://IP:8000`.

Dos modelos:
| Modelo | Tareas | Ejemplo |
|---|---|---|
| **Potente** | Analiza y propone: títulos y metas Yoast, resumen de la auditoría | `gpt-5` |
| **Económico** | Mecánicas: alt de imágenes, llms.txt | `gpt-5-mini` |

Si el económico está vacío se usa el potente. *Enviar imágenes al modelo económico* hace que el alt
se escriba viendo la imagen. Con OpenAI se envía `max_completion_tokens` y `reasoning_effort`
(potente: `medium`, económico: `low`); si un modelo no acepta algún parámetro, se reintenta sin él.

Probar con el botón **Probar IA** en Ajustes (prueba los dos modelos).

## Control de consumo de tokens
* La IA nunca recibe HTML: solo JSON resumido (título, meta, H1, 500 caracteres de texto,
  búsquedas reales de GSC, problemas).
* Solo se procesan páginas con problemas de título/meta, ordenadas por impresiones,
  hasta *Máx. páginas por auditoría a la IA* (15 por defecto).
* *Días sin tocar una página tras un cambio* (30) evita reescribir antes de medir.
* El consumo real queda en cada auditoría (campo *Tokens IA* y nota con el desglose por modelo).

## Seguridad
* Tokens y contraseñas solo visibles para *SEO: Administrador* (Odoo no cifra campos:
  proteger el acceso a la base de datos y los backups).
* El plugin solo responde a usuarios con `manage_options`.
* Cada cambio guarda el valor original que devuelve WordPress -> **Revertir** con un clic.
