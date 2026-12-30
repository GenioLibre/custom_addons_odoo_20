import { registry } from "@web/core/registry";
import { CopyButton } from "@web/core/copy_button/copy_button";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { Component, useProps, xml } from "@odoo/owl";

/** Copia un campo HTML con su formato, para pegarlo en el editor de WordPress. */
class CopyHtmlField extends Component {
    static template = xml`<CopyButton className="'btn-primary'" icon="'content_copy'" copyText="'Copiar texto'" successText="'Copiado'" content="() => this.content()"/>`;
    static components = { CopyButton };
    props = useProps(standardFieldProps);

    content() {
        const html = String(this.props.record.data[this.props.name] || "");
        const doc = new DOMParser().parseFromString(html, "text/html");
        const code = doc.body.children.length === 1 && doc.body.querySelector(":scope > pre");
        if (code) {
            return code.textContent;
        }
        return [
            new ClipboardItem({
                "text/html": new Blob([html], { type: "text/html" }),
                "text/plain": new Blob([html], { type: "text/plain" }),
            }),
        ];
    }
}

registry.category("fields").add("gl_seo_copy_html", {
    component: CopyHtmlField,
    supportedTypes: ["html"],
});
