/** @odoo-module */

import { Many2XBinary } from "@web/views/fields/many2x_binary/many2x_binary";
import { FileModel } from "@web/core/file_viewer/file_model";
import { patch } from "@web/core/utils/patch";
import { useFileViewer } from "@web/core/file_viewer/file_viewer_hook";

const Many2XBinaryPatch = {
    setup() {
        super.setup(...arguments);
        this.fileViewer = useFileViewer();
    },
    onClickPreview(id) {
        const files = this.props.files.map((f) =>
            Object.assign(new FileModel(), {
                id: f.id,
                name: f.name,
                mimetype: f.mimetype,
            })
        );
        const file = files.find((f) => f.id === id);
        if (file) {
            this.fileViewer.open(file, files);
        }
    },
};

patch(Many2XBinary.prototype, Many2XBinaryPatch);
