import { patch } from "@web/core/utils/patch";
import { FormRenderer } from "@web/views/form/form_renderer";
// mail define mailLayout() en su parche del FormRenderer: este lo envuelve.
import "@mail/chatter/web/form_renderer";

/**
 * GL SEO: el chatter siempre debajo del formulario, también en pantallas grandes,
 * para que el formulario use todo el ancho.
 */
patch(FormRenderer.prototype, {
    mailLayout(hasAttachmentContainer) {
        const layout = super.mailLayout(hasAttachmentContainer);
        if (!this.props.record?.resModel?.startsWith("gl.seo.")) {
            return layout;
        }
        if (layout === "SIDE_CHATTER") {
            return "BOTTOM_CHATTER";
        }
        if (layout === "EXTERNAL_COMBO_XXL") {
            return "EXTERNAL_COMBO";
        }
        return layout;
    },
});
