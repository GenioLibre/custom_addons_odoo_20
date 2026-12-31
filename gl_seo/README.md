# GenioLibre – Odoo SEO (`gl_seo`)

Auditoría SEO periódica para webs WordPress, con IA (ChatGPT u otra API OpenAI-compatible)
y propuestas de cambio que se aprueban, aplican y revierten desde Odoo.

## Cómo funciona

```
Alta manual de cada web (URL + plugin + Application Password) ──► gl.seo.website
                                                                │
Cron horario (webs con "Próxima auditoría" vencida):            ▼
  1. Rastreo (sitemap Yoast / Rank Math, robots.txt, llms.txt, on-page)   sin IA
  2. Google: Search Console, GA4, Tag Manager, PageSpeed       solo lectura
  3. Reglas SEO deterministas -> problemas + puntuación         sin IA
     páginas técnicas (carrito, checkout...) -> "No indexar"   sin IA
  4. IA redacta propuestas SOLO donde hay problemas            pocos tokens
       · títulos / metas Yoast o Rank Math (top N páginas por impresiones)
       · alt de imágenes (con modelo de visión opcional)
       · llms.txt
     robots.txt / política de bots IA                          sin IA
     análisis IA página a página (páginas principales)         modelo potente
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
4. **Probar conexión WordPress**. La pestaña WordPress muestra el **Plugin SEO** detectado.

> Funciona con **Yoast SEO** o **Rank Math** (plugin GL SEO Connector 1.2.0 o superior para Rank Math).
> Títulos, metas, keyword principal y "No indexar" se escriben en los campos del plugin activo; si están
> los dos, se usa Yoast. En Rank Math solo se cambia la keyword principal y se conservan las secundarias.
> Sin ninguno de los dos, la auditoría funciona pero no se crean ni aplican cambios de títulos y metas.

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
| **Potente** | Analiza y propone: títulos y metas, resumen de la auditoría | `gpt-5` |
| **Económico** | Mecánicas: alt de imágenes, llms.txt | `gpt-5-mini` |

Si el económico está vacío se usa el potente. *Enviar imágenes al modelo económico* hace que el alt
se escriba viendo la imagen. Con OpenAI se envía `max_completion_tokens` y `reasoning_effort`
(potente: `medium`, económico: `low`); si un modelo no acepta algún parámetro, se reintenta sin él.

Probar con el botón **Probar IA** en Ajustes (prueba los dos modelos).

## Páginas técnicas y "No indexar"
El módulo audita las URLs del sitemap (Yoast o Rank Math). Las páginas que no aportan en Google se marcan como
**técnicas** y no cuentan para la puntuación ni se mandan a la IA:
* carrito, checkout y mi cuenta de WooCommerce (el plugin las identifica);
* por patrón de URL: gracias / pedido recibido, acceso, búsqueda interna, URLs con parámetros
  (`add-to-cart`, `orderby`...), etiquetas, autor, archivos de fecha, feeds y adjuntos.

Si una página técnica es indexable, la auditoría crea una propuesta **No indexar**: al aplicarla, Yoast o Rank Math
le pone `noindex` y la saca del sitemap. Se revierte como cualquier propuesta. También hay un botón
**No indexar** en la página (o en la lista, para varias a la vez). Requiere el plugin **1.1.0**.
Los archivos (etiquetas, autor, fecha) no son páginas de WordPress: se desactivan en
*Yoast > Ajustes > "Mostrar en los resultados de búsqueda"* o en *Rank Math > Títulos y metas*.

En cada web, *Automatización > URLs excluidas*: una por línea; las URLs que contengan ese texto no se rastrean.

## Análisis IA página a página
Con IA configurada, el **modelo potente** analiza las páginas principales de contenido (las de más
impresiones, hasta *Máx. páginas a analizar con IA*, 10 por defecto) con su texto, encabezados y las
búsquedas reales de Search Console. Evalúa lo que las reglas no pueden: intención de búsqueda, calidad del
contenido, E-E-A-T, estructura, enlaces internos y conversión. Deja una **nota IA** (0-100), un resumen y
problemas con origen *IA*. No cambia la puntuación de la web, que sigue siendo de las reglas.

La pestaña **Encabezados** de cada página muestra la estructura actual (H1 → H6, marcando los de cabecera y
pie del tema) y, tras el análisis IA, la **estructura recomendada** con lo que cambia ("antes: …" o "nuevo").
Se aplica a mano en WordPress. Las reglas avisan de saltos de nivel (H2 → H4) y encabezados vacíos.

Una página no se vuelve a analizar hasta que cambie su contenido o pasen los *días sin tocar*.
Botón **Analizar con IA** en la página (o en la lista, hasta 20) para hacerlo al momento.

## Solución de un problema con IA

Abre un problema (Auditoría > Problemas) y pulsa **Pedir solución a la IA**. Una sola consulta al modelo potente
(unas pocas cientos de neuronas en Cloudflare) devuelve:

- **Para copiar y pegar**: el texto final (descripción de producto, párrafo, sección) o el código técnico
  (JSON-LD, robots, CSS), con botón de copiar. Los datos que no están en la web salen como `[COMPLETAR: ...]`
  y se listan aparte: la IA no inventa material, medidas, precios ni plazos.
- **Dónde** y **Pasos**: la ruta en WordPress según el tema, el constructor (WPBakery, Elementor, Divi,
  Gutenberg, detectado en el rastreo), el plugin SEO y si es producto de WooCommerce.

Pulsa **Marcar como resuelto** al terminar (también sin pedir solución): la próxima auditoría lo comprueba; si sigue apareciendo, vuelve como pendiente con un aviso. Con *Habilitar copiar prompts* también sale la pestaña de IA manual.

## Oportunidades de Search Console
Sin IA y con los datos que ya se descargan (búsquedas × páginas de los últimos 28 días y los 28 anteriores),
cada página de contenido recibe problemas de origen *Search Console*. No restan puntuación: son mejoras.

| Código | Cuándo |
|---|---|
| `gsc_striking` | Búsquedas en posición 5-20 con 20 o más impresiones: a un empujón de los primeros puestos. |
| `gsc_low_ctr` | En el top 10, con 50+ impresiones y un CTR 2 puntos por debajo de lo esperable para su posición. |
| `gsc_zero_clicks` | 20+ impresiones y 0 clics estando en el top 10. |
| `gsc_title_gap` / `gsc_lead_gap` | El título o el primer párrafo no usan las palabras de la búsqueda principal. |
| `gsc_decay` | Los clics bajaron un 25 % o más frente a los 28 días anteriores (con 10+ clics antes). |
| `gsc_cannibal` | Dos o más páginas se reparten las impresiones de la misma búsqueda. |

`gsc_low_ctr`, `gsc_zero_clicks` y `gsc_title_gap` generan propuesta de título/meta; la IA recibe las
búsquedas reales, las palabras que faltan y los títulos de las otras páginas para no repetirlos.
Las búsquedas de cada página se ven en la pestaña **Búsquedas** de la página.

## Otras reglas
* **Entre páginas:** títulos, metas y H1 duplicados; canonical que apunta a una página con noindex.
* **Por página:** soft 404 (responde 200 pero dice "no encontrada"), noindex también por cabecera
  X-Robots-Tag, `nosnippet`, varias etiquetas title/description, sin viewport, canonical relativo o http://,
  autor y fecha en artículos.
* **Texto oculto con órdenes para IA** (`hidden_ai_instructions`): comentarios o elementos ocultos que dicen
  "ignora las instrucciones…". Es spam para Google y suele indicar un hackeo. Además, el texto oculto no se
  envía a la IA y los prompts le indican que ignore cualquier instrucción del contenido.
* **Confianza (E-E-A-T):** enlaces a Quiénes somos, Contacto, Privacidad y Términos.
* **Bots en robots.txt** (lectura según RFC 9309): bloquear Googlebot/Bingbot es crítico; bloquear bots de
  búsqueda con IA (OAI-SearchBot, Claude-SearchBot, PerplexityBot…) saca la web de sus respuestas; bloquear
  los de entrenamiento (GPTBot, ClaudeBot, Google-Extended…) es una decisión válida. Si robots.txt no aplica
  la *Política bots IA* de la web, se propone corregirlo.

## Mantenimiento de reglas
Parte de las reglas se adaptó del proyecto [everyinfra/seo-skills](https://github.com/everyinfra/seo-skills)
(licencia Apache-2.0). El módulo **no depende** de ese código: tiene su propia versión.

En **Ajustes > SEO > Reglas SEO** se ve de qué versión salen y cuándo se revisaron. El botón **Buscar cambios
en las reglas** (y un cron semanal) consulta la API pública de GitHub y lista qué archivos de origen cambiaron
desde entonces, con la parte de `gl_seo` que hay que revisar. Para actualizar:

1. Leer los cambios listados (enlace a cada archivo y a la comparación completa).
2. Ajustar la constante o la regla indicada. Los umbrales están al principio de cada archivo:
   `services/gsc_insights.py`, `services/robots_policy.py` (y `AI_BOTS` del plugin si cambian los bots),
   `services/rules.py`, `services/ai_client.py` (`DEPRECATED_SIGNALS`, `SLOP_TERMS`).
3. Cambiar `UPSTREAM_COMMIT`, `UPSTREAM_DATE` y `RULES_REVIEWED` en `services/rules_source.py`.

Los umbrales son criterio de ese proyecto, no de Google: sirven para priorizar.

## Cloudflare Workers AI y límite gratis
Endpoint `https://api.cloudflare.com/client/v4/accounts/ID/ai/v1`, modelos p. ej. `@cf/openai/gpt-oss-120b` (potente) y
`@cf/meta/llama-4-scout-17b-16e-instruct` (económico, ve imágenes). El módulo estima las neuronas de cada llamada
(tabla `CF_NEURONS` en `services/ai_client.py`) y al llegar a *Ajustes > SEO > Límite diario de neuronas* (10 000 =
solo lo gratis) detiene la IA hasta las 00:00 UTC y avisa en el chatter de la web.

## IA manual (temporal, sin API)
Para probar sin pagar API: activar *Ajustes > SEO > Habilitar copiar prompts* y en la página, pestaña **IA manual (temporal)** > **Generar prompt**. Se copia el
prompt a ChatGPT, DeepSeek u otro chat, se pega la respuesta (JSON) y **Procesar respuesta**. Guarda lo mismo que
el análisis IA (nota, resumen, problemas, encabezados recomendados) y crea la propuesta de título/meta.

## Control de consumo de tokens
* La IA nunca recibe HTML: solo JSON resumido (título, meta, H1, primer párrafo, búsquedas reales de GSC,
  problemas). Las búsquedas se descargan una vez por auditoría para todo el sitio, no página a página.
* Solo se procesan páginas con problemas de título/meta (o de CTR en Search Console), ordenadas por impresiones,
  hasta *Máx. páginas por auditoría a la IA* (15 por defecto).
* *Días sin tocar una página tras un cambio* (30) evita reescribir antes de medir.
* El consumo real queda en cada auditoría (campo *Tokens IA* y nota con el desglose por modelo).

## Seguridad
* Tokens y contraseñas solo visibles para *SEO: Administrador* (Odoo no cifra campos:
  proteger el acceso a la base de datos y los backups).
* El plugin solo responde a usuarios con `manage_options`.
* Cada cambio guarda el valor original que devuelve WordPress -> **Revertir** con un clic.

## Créditos
Reglas de Search Console, lectura de robots.txt, soft 404, duplicados, E-E-A-T y listas de los prompts
adaptadas de [everyinfra/seo-skills](https://github.com/everyinfra/seo-skills), © EveryInfra, licencia
Apache-2.0. Cada archivo adaptado lo indica en su cabecera.
