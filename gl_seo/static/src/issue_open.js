import { patch } from "@web/core/utils/patch";
import { useService } from "@web/core/utils/hooks";
import { X2ManyField } from "@web/views/fields/x2many/x2many_field";

/**
 * GL SEO: en las listas de problemas (dentro de la auditoría o de la página), clic en la fila
 * abre el problema en pantalla completa, donde se puede pedir y copiar la solución.
 */
patch(X2ManyField.prototype, {
    setup() {
        super.setup(...arguments);
        this.glSeoAction = useService("action");
    },

    async openRecord(record) {
        if (this.list?.resModel === "gl.seo.issue" && record?.resId) {
            return this.glSeoAction.doAction({
                type: "ir.actions.act_window",
                name: "Problema",
                res_model: "gl.seo.issue",
                res_id: record.resId,
                views: [[false, "form"]],
                target: "current",
            });
        }
        return super.openRecord(...arguments);
    },
});
