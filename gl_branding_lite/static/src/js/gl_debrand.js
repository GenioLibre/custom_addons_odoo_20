/** @odoo-module **/

import { t } from "@odoo/owl";
import { dialogProps } from "@web/core/dialog/dialog";
import { LazyTranslatedString } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { session } from "@web/session";

/**
 * Sustituye "Odoo" por el nombre de marca en todos los textos traducibles
 * de la interfaz (_t y textos de plantillas OWL), en cualquier idioma.
 * Se aplica sobre la plantilla del texto, antes de insertar valores,
 * para no alterar datos del usuario que contengan la palabra "Odoo".
 */
const BRAND = session.gl_brand_name || document.title || "";
const ODOO_RE = /\bOdoo(?: S\.A\.|(?!\w))/g;

function debrand(text) {
    return typeof text === "string" && text.includes("Odoo") ? text.replace(ODOO_RE, BRAND) : text;
}

if (BRAND && !BRAND.includes("Odoo")) {
    patch(LazyTranslatedString.prototype, {
        translate() {
            const source = String.prototype.valueOf.call(this);
            if (!this.substitutions.length) {
                return debrand(super.translate());
            }
            if (!source.includes("Odoo")) {
                return super.translate();
            }
            // Quitar la marca de la plantilla traducida y después insertar los valores,
            // para no alterar datos del usuario que contengan "Odoo".
            const template = new LazyTranslatedString(source, [], this.context).translate();
            return new LazyTranslatedString(template, this.substitutions, "gl_branding_lite").translate();
        },
    });

    // Título por defecto de los diálogos.
    dialogProps.title = t.string().optional(BRAND);
}
