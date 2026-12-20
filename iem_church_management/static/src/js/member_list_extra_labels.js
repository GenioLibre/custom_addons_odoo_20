import { patch } from "@web/core/utils/patch";
import { FormLabel } from "@web/views/form/form_label";
import { ListRenderer } from "@web/views/list/list_renderer";

/**
 * Member lists let each list name its extra columns (Sí/No, Monto, Texto, Imagen).
 * A field with options="{'iem_label_field': 'boolean_extra_label'}" shows the text of
 * that field instead of its own label: in a list, read from the parent record; in a
 * form, from the record itself.
 */
function customLabel(record, options) {
    const labelField = options?.iem_label_field;
    const label = labelField && record?.data?.[labelField];
    return typeof label === "string" && label.trim() ? label.trim() : null;
}

patch(ListRenderer.prototype, {
    getActiveColumns() {
        const parent = this.props.list._parent;
        return super.getActiveColumns(...arguments).map((column) => {
            const label = customLabel(parent, column.options);
            return label ? { ...column, label } : column;
        });
    },
});

patch(FormLabel.prototype, {
    get iemLabel() {
        return customLabel(this.props.record, this.props.fieldInfo.options) || this.props.string;
    },
});
