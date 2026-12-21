import { Component, onWillStart, proxy } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { deserializeDate, deserializeDateTime, formatDate, formatDateTime } from "@web/core/l10n/dates";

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
            dateFrom: false,
            dateTo: false,
            preset: "this_month",
            loading: false,
            refreshing: false,
        });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.loading = true;
        try {
            const data = await this.orm.call("project.marketing", "get_paid_dashboard_data", [], {
                account_id: this.state.accountId || false,
                partner_id: this.state.partnerId || false,
                date_from: this.state.dateFrom || false,
                date_to: this.state.dateTo || false,
            });
            this.state.dateFrom = data.date_from;
            this.state.dateTo = data.date_to;
            this.state.data = data;
        } finally {
            this.state.loading = false;
        }
    }

    onFilterChange(field, ev) {
        this.state[field] = parseInt(ev.target.value) || false;
        this.load();
    }

    // ---- fechas ----
    iso(d) {
        const pad = (n) => String(n).padStart(2, "0");
        return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    }
    get presets() {
        return [
            ["this_month", "Este mes"],
            ["last_month", "Mes pasado"],
            ["last_7", "Últimos 7 días"],
            ["last_30", "Últimos 30 días"],
            ["this_year", "Este año"],
        ];
    }
    applyPreset(key) {
        const today = new Date();
        const y = today.getFullYear();
        const m = today.getMonth();
        let from = new Date(y, m, 1);
        let to = today;
        if (key === "last_month") {
            from = new Date(y, m - 1, 1);
            to = new Date(y, m, 0);
        } else if (key === "last_7" || key === "last_30") {
            from = new Date(y, m, today.getDate() - (key === "last_7" ? 6 : 29));
        } else if (key === "this_year") {
            from = new Date(y, 0, 1);
        }
        this.state.preset = key;
        this.state.dateFrom = this.iso(from);
        this.state.dateTo = this.iso(to);
        this.load();
    }
    showFrom(dateStr) {
        const [y, m] = dateStr.split("-").map(Number);
        this.state.preset = "custom";
        this.state.dateFrom = this.iso(new Date(y, m - 1, 1));
        this.state.dateTo = this.iso(new Date(y, m, 0));
        this.load();
    }
    onDateChange(field, ev) {
        if (!ev.target.value) {
            return;
        }
        this.state[field] = ev.target.value;
        this.state.preset = "custom";
        this.load();
    }
    get periodLabel() {
        const found = this.presets.find(([key]) => key === this.state.preset);
        return found ? found[1] : "Rango elegido";
    }

    async refreshNow() {
        this.state.refreshing = true;
        try {
            const res = await this.orm.call("project.marketing", "action_refresh_paid_dashboard", []);
            const problems = res.failed || (res.daily_errors || []).length;
            this.notification.add(
                `Publicaciones actualizadas: ${res.done}` +
                    (res.failed ? ` · Con error: ${res.failed}` : "") +
                    ((res.daily_errors || []).length ? ` · Métricas por día con error: ${res.daily_errors.join(" | ")}` : ""),
                { type: problems ? "warning" : "success", sticky: Boolean(problems) }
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
    dateOnly(value) {
        return value ? formatDate(deserializeDate(value)) : "—";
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
        return k.budget ? Math.min(100, (k.lifetime_spend / k.budget) * 100) : 0;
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
    openCampaignState(state) {
        this.action.doAction({
            type: "ir.actions.act_window",
            name: `Campañas ${state.label}`,
            res_model: "marketing.meta.campaign",
            views: [[false, "list"], [false, "form"]],
            domain: [["id", "in", state.ids]],
        });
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
