import { Component, onWillStart, proxy } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates";

export class PaidMarketingDashboard extends Component {
    static template = "gl_geniolibre.PaidMarketingDashboard";

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.state = proxy({
            data: null,
            accountId: false,
            partnerId: false,
            loading: false,
            refreshing: false,
        });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.loading = true;
        try {
            this.state.data = await this.orm.call("project.marketing", "get_paid_dashboard_data", [], {
                account_id: this.state.accountId || false,
                partner_id: this.state.partnerId || false,
            });
        } finally {
            this.state.loading = false;
        }
    }

    onFilterChange(field, ev) {
        this.state[field] = parseInt(ev.target.value) || false;
        this.load();
    }

    async refreshNow() {
        this.state.refreshing = true;
        try {
            const res = await this.orm.call("project.marketing", "action_refresh_paid_dashboard", []);
            this.notification.add(
                `Actualizadas: ${res.done}` + (res.failed ? ` · Con error: ${res.failed}` : ""),
                { type: res.failed ? "warning" : "success" }
            );
        } finally {
            this.state.refreshing = false;
        }
        await this.load();
    }

    // ---- formato ----
    money(value) {
        const { symbol, position } = this.state.data.currency;
        const num = (value || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
        return position === "after" ? `${num} ${symbol}` : `${symbol} ${num}`;
    }
    int(value) {
        return Math.round(value || 0).toLocaleString();
    }
    pct(value) {
        return `${(value || 0).toLocaleString(undefined, { maximumFractionDigits: 2 })} %`;
    }
    date(value) {
        return value ? formatDateTime(deserializeDateTime(value)) : "—";
    }
    barWidth(value, rows) {
        const max = Math.max(...rows.map((r) => r.spend || 0), 0);
        return max ? `${Math.max(2, (value / max) * 100)}%` : "0%";
    }
    get budgetUsed() {
        const k = this.state.data.kpis;
        return k.budget ? Math.min(100, (k.spend / k.budget) * 100) : 0;
    }

    // ---- navegación ----
    baseDomain() {
        const domain = [["platform", "=", "meta"]];
        if (this.state.accountId) {
            domain.push(["ad_account_id", "=", this.state.accountId]);
        }
        if (this.state.partnerId) {
            domain.push(["partner_id", "=", this.state.partnerId]);
        }
        return domain;
    }
    openPublications(name, extraDomain = []) {
        this.action.doAction({
            type: "ir.actions.act_window",
            name,
            res_model: "project.marketing",
            views: [[false, "list"], [false, "kanban"], [false, "form"]],
            domain: [...this.baseDomain(), ...extraDomain],
        });
    }
    openState(state) {
        this.openPublications(state.label, [["marketing_state", "=", state.key]]);
    }
    openAlert(alert) {
        if (alert.count) {
            this.openPublications(alert.label, [["id", "in", alert.ids]]);
        }
    }
    openClient(client) {
        this.openPublications(client.name, [["partner_id", "=", client.id]]);
    }
    openRecord(model, id) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: model,
            res_id: id,
            views: [[false, "form"]],
        });
    }
    async openImport() {
        const action = await this.orm.call("project.marketing.dashboard", "action_open_import_wizard", []);
        await this.action.doAction(action, { onClose: () => this.load() });
    }
}

registry.category("actions").add("gl_paid_marketing_dashboard", PaidMarketingDashboard);
