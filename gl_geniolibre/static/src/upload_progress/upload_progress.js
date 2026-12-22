import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { checkFileSize } from "@web/core/utils/files";
import { FileInput } from "@web/core/file_input/file_input";
import { Many2XBinary } from "@web/views/fields/many2x_binary/many2x_binary";
import {
    Many2ManyBinaryField,
    many2ManyBinaryField,
} from "@web/views/fields/many2many_binary/many2many_binary_field";

function formatMB(bytes) {
    return (bytes / (1024 * 1024)).toFixed(1);
}

/**
 * Sube con XMLHttpRequest (fetch no informa el avance de la subida).
 */
function uploadWithProgress(route, params, onProgress) {
    const formData = new FormData();
    for (const [key, value] of Object.entries(params)) {
        if (Array.isArray(value)) {
            for (const val of value) {
                formData.append(key, val);
            }
        } else {
            formData.append(key, value);
        }
    }
    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", route);
        xhr.upload.addEventListener("progress", (ev) => {
            if (ev.lengthComputable) {
                onProgress(ev.loaded, ev.total);
            }
        });
        xhr.addEventListener("load", () => {
            if (xhr.status === 413) {
                reject(new Error(_t("El archivo es demasiado grande para el servidor.")));
            } else if (xhr.status >= 400) {
                reject(new Error(_t("Error al subir el archivo (código %s).", xhr.status)));
            } else {
                resolve(xhr.responseText);
            }
        });
        xhr.addEventListener("error", () =>
            reject(new Error(_t("Se perdió la conexión durante la subida.")))
        );
        xhr.addEventListener("abort", () => reject(new Error(_t("Subida cancelada."))));
        xhr.send(formData);
    });
}

export class GlProgressFileInput extends FileInput {
    static template = "gl_geniolibre.ProgressFileInput";

    setup() {
        super.setup();
        this.glNotification = useService("notification");
        Object.assign(this.state, { progress: null, loaded: 0, total: 0 });
        this.uploadFiles = async (route, params) => {
            const files = params.ufile || [];
            for (const file of files) {
                if (!checkFileSize(file.size, this.glNotification)) {
                    return null;
                }
            }
            Object.assign(this.state, { progress: 0, loaded: 0, total: 0 });
            const text = await uploadWithProgress(route, params, (loaded, total) => {
                Object.assign(this.state, {
                    loaded,
                    total,
                    progress: Math.min(100, Math.floor((loaded * 100) / total)),
                });
            });
            const parsed = JSON.parse(text);
            if (parsed.error) {
                throw new Error(parsed.error);
            }
            return parsed;
        };
    }

    get progressText() {
        const { progress, loaded, total } = this.state;
        if (progress >= 100) {
            return _t("Procesando en el servidor…");
        }
        if (!total) {
            return _t("Iniciando subida…");
        }
        return _t("%(loaded)s de %(total)s MB", {
            loaded: formatMB(loaded),
            total: formatMB(total),
        });
    }

    async onFileInputChange() {
        try {
            await super.onFileInputChange();
        } catch (error) {
            this.state.isDisable = false;
            this.glNotification.add(error.message, {
                title: _t("No se pudo subir el archivo"),
                type: "danger",
            });
        } finally {
            this.state.progress = null;
        }
    }
}

export class GlProgressMany2XBinary extends Many2XBinary {
    static components = { ...Many2XBinary.components, FileInput: GlProgressFileInput };
}

export class GlProgressMany2ManyBinaryField extends Many2ManyBinaryField {
    static components = {
        ...Many2ManyBinaryField.components,
        Many2XBinary: GlProgressMany2XBinary,
    };
}

registry.category("fields").add("gl_many2many_binary_progress", {
    ...many2ManyBinaryField,
    component: GlProgressMany2ManyBinaryField,
});
