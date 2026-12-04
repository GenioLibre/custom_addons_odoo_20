/** @odoo-module **/

import { Component, onMounted, onPatched, useRef } from "@odoo/owl";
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
    static props = { ...standardFieldProps };

    setup() {
        this.root = useRef("root");
        this.lastState = null;
        onMounted(() => this.syncTab());
        onPatched(() => this.syncTab());
    }

    syncTab() {
        const state = this.props.record.data[this.props.name];
        if (state === this.lastState) {
            return;
        }
        this.lastState = state;
        const sheet = this.root.el?.closest(".o_form_renderer, .o_form_view");
        const link = sheet?.querySelector(`.o_notebook_headers a[name="${STAGE_PAGE[state]}"]`);
        if (link && !link.classList.contains("active")) {
            link.click();
        }
    }
}

registry.category("fields").add("gl_confection_stage_tab", {
    component: GlConfectionStageTab,
    supportedTypes: ["selection"],
});
