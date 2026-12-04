/** @odoo-module **/

import { Component, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

const STAGE_PAGE = {
    design: "confection_design",
    printing: "confection_printing",
    cutting: "confection_cutting",
    sewing: "confection_sewing",
    delivery: "confection_delivery",
    replacement: "confection_replacements",
    done: "confection_replacements",
};

// Abre el tab de la etapa actual cuando cambia la etapa.
export class GlConfectionStageTab extends Component {
    static template = "gl_tithor.GlConfectionStageTab";
    props = useProps(standardFieldProps);
    lastState = null;

    // Se lee en cada render: si la etapa cambió, abre su tab.
    get stage() {
        const state = this.props.record.data[this.props.name];
        if (state !== this.lastState) {
            this.lastState = state;
            setTimeout(() => {
                const link = document.querySelector(
                    `.o_form_view .o_notebook_headers a[name="${STAGE_PAGE[state]}"]`
                );
                if (link && !link.classList.contains("active")) {
                    link.click();
                }
            });
        }
        return state;
    }
}

registry.category("fields").add("gl_confection_stage_tab", {
    component: GlConfectionStageTab,
    supportedTypes: ["selection"],
});
