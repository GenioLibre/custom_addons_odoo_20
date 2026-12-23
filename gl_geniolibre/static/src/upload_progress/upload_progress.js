import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { checkFileSize } from "@web/core/utils/files";
import { uuid } from "@web/core/utils/strings";
import { FileInput } from "@web/core/file_input/file_input";
import { Many2XBinary } from "@web/views/fields/many2x_binary/many2x_binary";
import {
    Many2ManyBinaryField,
    many2ManyBinaryField,
} from "@web/views/fields/many2many_binary/many2many_binary_field";

function formatMB(bytes) {
    return (bytes / (1024 * 1024)).toFixed(1);
}

const CHUNK_SIZE = 4 * 1024 * 1024;
const CHUNK_ROUTE = "/gl_geniolibre/upload_chunk";
// Sin avance durante este tiempo se corta el envío y se repite el trozo.
const STALL_TIMEOUT = 60000;
const RETRY_DELAYS = [1000, 3000, 6000, 12000];

class RetryableUploadError extends Error {}

/**
 * Envía un trozo con XMLHttpRequest (fetch no informa el avance de la subida).
 */
function sendChunk(params, onProgress) {
    const formData = new FormData();
    for (const [key, value] of Object.entries(params)) {
        formData.append(key, value);
    }
    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        let stallTimer;
        const watchStall = () => {
            clearTimeout(stallTimer);
            stallTimer = setTimeout(() => xhr.abort(), STALL_TIMEOUT);
        };
        const lost = () =>
            reject(new RetryableUploadError(_t("Se perdió la conexión durante la subida.")));
        xhr.open("POST", CHUNK_ROUTE);
        xhr.upload.addEventListener("progress", (ev) => {
            watchStall();
            onProgress(ev.loaded);
        });
        xhr.addEventListener("load", () => {
            let data = null;
            try {
                data = JSON.parse(xhr.responseText);
            } catch {
                // Página de error de Odoo o del proxy, o sesión vencida.
            }
            if (xhr.status < 400 && data) {
                resolve(data);
            } else if (xhr.status >= 500 || [408, 429].includes(xhr.status)) {
                reject(
                    new RetryableUploadError(
                        _t("Error al subir el archivo (código %s).", xhr.status)
                    )
                );
            } else if (data?.error) {
                reject(new Error(data.error));
            } else if (xhr.status === 413) {
                reject(new Error(_t("El archivo es demasiado grande para el servidor.")));
            } else {
                reject(
                    new Error(
                        _t("Error al subir el archivo (código %s). Recarga la página.", xhr.status)
                    )
                );
            }
        });
        xhr.addEventListener("error", lost);
        xhr.addEventListener("abort", lost);
        xhr.addEventListener("loadend", () => clearTimeout(stallTimer));
        watchStall();
        xhr.send(formData);
    });
}

/**
 * Sube un archivo por trozos. Así no choca con los límites de tamaño o tiempo
 * del servidor o del proxy, y un corte solo repite el trozo actual.
 */
async function uploadFile(file, params, onProgress) {
    const uploadId = uuid();
    let offset = 0;
    while (true) {
        const blob = file.slice(offset, offset + CHUNK_SIZE);
        const chunkParams = {
            csrf_token: params.csrf_token,
            model: params.model || "",
            id: params.id || 0,
            upload_id: uploadId,
            offset,
            total: file.size,
            filename: file.name,
            mimetype: file.type,
            ufile: blob,
        };
        let result;
        for (let attempt = 0; !result; attempt++) {
            try {
                result = await sendChunk(chunkParams, (loaded) =>
                    onProgress(offset + Math.min(loaded, blob.size))
                );
            } catch (error) {
                if (!(error instanceof RetryableUploadError) || attempt >= RETRY_DELAYS.length) {
                    throw error;
                }
                await new Promise((resolve) => setTimeout(resolve, RETRY_DELAYS[attempt]));
            }
        }
        if (Array.isArray(result)) {
            return result;
        }
        offset = result.received;
    }
}

export class GlProgressFileInput extends FileInput {
    static template = "gl_geniolibre.ProgressFileInput";

    setup() {
        super.setup();
        this.glNotification = useService("notification");
        Object.assign(this.state, { progress: null, loaded: 0, total: 0 });
        this.uploadFiles = async (_route, params) => {
            const files = params.ufile || [];
            for (const file of files) {
                if (!checkFileSize(file.size, this.glNotification)) {
                    return null;
                }
            }
            const total = files.reduce((sum, file) => sum + file.size, 0);
            Object.assign(this.state, { progress: 0, loaded: 0, total });
            const uploaded = [];
            let done = 0;
            for (const file of files) {
                const result = await uploadFile(file, params, (loaded) => {
                    Object.assign(this.state, {
                        loaded: done + loaded,
                        progress: Math.min(100, Math.floor(((done + loaded) * 100) / total)),
                    });
                });
                uploaded.push(...result);
                done += file.size;
            }
            return uploaded;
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
            // Sin esto no se puede volver a elegir el mismo archivo.
            const input = this.fileInputRef();
            if (input) {
                input.value = null;
            }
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
