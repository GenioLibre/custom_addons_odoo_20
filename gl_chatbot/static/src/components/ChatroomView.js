import { Component, onWillDestroy, onWillStart, proxy, signal, useProps } from "@odoo/owl";
import { formatCurrency } from "@web/core/currency";
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { getDataURLFromFile } from "@web/core/utils/urls";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";

const ROOM_FIELDS = ["name", "partner_id", "last_message", "last_message_time"];
const MESSAGE_FIELDS = ["sender", "message", "timestamp", "media_filename", "message_type"];
const ATTACHMENT_LIMITS = {
    "image/jpeg": 5,
    "image/png": 5,
    "application/pdf": 90,
    "application/vnd.ms-excel": 90,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": 90,
};
const EMOJIS = ["😀", "❤️", "😍", "🤣", "😊", "🙏", "😭", "🥰", "😘", "😅", "👍", "🔥", "💕", "😎", "🤔", "😁", "🎉", "😆"];

export class ChatroomView extends Component {
    static template = "gl_chatbot.ChatroomView";
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.suggestionId = signal("");
        this.customReply = signal("");
        this.draft = signal("");
        this.input = signal.ref();
        this.fileInput = signal.ref();
        this.emojis = EMOJIS;
        this.selectionRequest = 0;
        this.state = proxy({
            rooms: [],
            selected: null,
            messages: [],
            partner: null,
            orders: [],
            canSell: false,
            suggestions: [],
            file: null,
            filePreview: null,
            activeTab: "reply",
            showEmojis: false,
            loading: false,
            refreshing: false,
            sending: false,
        });

        onWillDestroy(() => URL.revokeObjectURL(this.state.filePreview));
        onWillStart(async () => {
            [this.state.canSell, this.state.suggestions] = await Promise.all([
                user.hasGroup("sales_team.group_sale_salesman"),
                this.orm.searchRead("mensajes.automaticos", [["activo", "=", true]], ["name", "contenido"], {
                    order: "prioridad asc, id asc",
                }),
            ]);
            await this.refresh();
        });
    }

    get suggestion() {
        return this.state.suggestions.find(({ id }) => String(id) === this.suggestionId());
    }

    formatDate(value) {
        return value ? formatDateTime(deserializeDateTime(value)) : "";
    }

    formatOrderAmount(order) {
        return formatCurrency(order.amount_total, order.currency_id[0]);
    }

    getOrderState(state) {
        return {
            draft: _t("Borrador"),
            sent: _t("Enviado"),
            sale: _t("Confirmado"),
            cancel: _t("Cancelado"),
        }[state] || state;
    }

    async refresh() {
        this.state.refreshing = true;
        try {
            this.state.rooms = await this.orm.searchRead(
                "whatsapp.chatroom", [["state", "=", "open"]], ROOM_FIELDS,
                { order: "last_message_time desc nulls last, id desc" }
            );
            const current = this.state.rooms.find(({ id }) => id === this.state.selected?.id);
            await this.selectRoom(current || this.state.rooms[0] || null);
        } finally {
            this.state.refreshing = false;
        }
    }

    async selectRoom(room) {
        const requestId = ++this.selectionRequest;
        if (this.state.selected?.id !== room?.id) {
            this.draft.set("");
            this.customReply.set("");
            this.suggestionId.set("");
            this.removeAttachment();
            this.state.showEmojis = false;
            this.state.messages = [];
            this.state.partner = null;
            this.state.orders = [];
        }
        this.state.selected = room;
        if (!room) {
            this.state.loading = false;
            return;
        }
        this.state.loading = true;
        const partnerId = room.partner_id?.[0];
        try {
            const [messages, partners, orders] = await Promise.all([
                this.orm.searchRead("whatsapp.chatmessage", [["chatroom_id", "=", room.id]], MESSAGE_FIELDS),
                partnerId ? this.orm.read("res.partner", [partnerId], ["display_name"]) : [],
                partnerId && this.state.canSell
                    ? this.orm.searchRead(
                          "sale.order", [["partner_id", "=", partnerId]],
                          ["name", "state", "date_order", "currency_id", "amount_total"],
                          { order: "date_order desc", limit: 10 }
                      )
                    : [],
            ]);
            if (requestId === this.selectionRequest) {
                this.state.messages = messages;
                this.state.partner = partners[0] || null;
                this.state.orders = orders;
            }
        } finally {
            if (requestId === this.selectionRequest) {
                this.state.loading = false;
            }
        }
    }

    openRecord(model, id, title, context = {}) {
        return this.action.doAction({
            type: "ir.actions.act_window",
            name: title,
            res_model: model,
            res_id: id || false,
            views: [[false, "form"]],
            target: "new",
            context,
        }, { onClose: () => this.refresh() });
    }

    openChatroom() {
        return this.openRecord("whatsapp.chatroom", this.state.selected.id, _t("Conversación"));
    }

    openPartner() {
        return this.openRecord("res.partner", this.state.partner.id, _t("Cliente"));
    }

    openOrder(order) {
        return this.openRecord("sale.order", order.id, order.name);
    }

    createQuotation() {
        return this.openRecord("sale.order", false, _t("Nueva cotización"), {
            default_partner_id: this.state.partner.id,
        });
    }

    openFilePicker() {
        this.fileInput().click();
    }

    handleFileChange(event) {
        const file = event.target.files[0];
        if (!file) {
            return;
        }
        const limit = ATTACHMENT_LIMITS[file.type];
        if (!limit || !file.size || file.size > limit * 1024 * 1024) {
            this.removeAttachment();
            this.notification.add(_t("Elige un archivo JPG, PNG, PDF o Excel dentro del tamaño permitido."), {
                type: "warning",
            });
            return;
        }
        URL.revokeObjectURL(this.state.filePreview);
        this.state.file = file;
        this.state.filePreview = file.type.startsWith("image/") ? URL.createObjectURL(file) : null;
    }

    removeAttachment() {
        URL.revokeObjectURL(this.state.filePreview);
        this.state.filePreview = null;
        this.state.file = null;
        const input = this.fileInput();
        if (input) {
            input.value = "";
        }
    }

    insertEmoji(emoji) {
        const input = this.input();
        const start = input.selectionStart;
        const end = input.selectionEnd;
        input.setRangeText(emoji, start, end, "end");
        this.draft.set(input.value);
        this.state.showEmojis = false;
        input.focus();
    }

    sendDraft() {
        return this.send(this.draft(), this.state.file, () => {
            this.draft.set("");
            this.removeAttachment();
            this.state.showEmojis = false;
        });
    }

    sendSuggestion() {
        return this.send(this.suggestion?.contenido);
    }

    sendCustomReply() {
        return this.send(this.customReply(), null, () => {
            this.customReply.set("");
        });
    }

    async send(text, file, onSent) {
        const roomId = this.state.selected?.id;
        if (!roomId || this.state.sending || (!text?.trim() && !file)) {
            return;
        }
        this.state.sending = true;
        try {
            const attachment = file && {
                name: file.name,
                mimetype: file.type,
                data: (await getDataURLFromFile(file)).split(",", 2)[1],
            };
            await this.orm.call("whatsapp.chatroom", "send_whatsapp_message", [[roomId], text, attachment || false]);
            onSent?.();
            await this.refresh();
        } finally {
            this.state.sending = false;
        }
    }
}

registry.category("actions").add("whatsapp.chatroom.owl", ChatroomView);
