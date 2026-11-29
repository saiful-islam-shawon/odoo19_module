/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

export class VatDashboard extends Component {
    static template = "zsl_vat.VatDashboard";
    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = useState({
            data: {},
            loaded: false,
            // Graphs start visible and retain each user's close/show choice.
            showBalanceTrend: window.localStorage.getItem("zsl_vat.show_balance_trend") !== "false",
            showPaymentTrend: window.localStorage.getItem("zsl_vat.show_payment_trend") !== "false",
            trendGrouping: window.localStorage.getItem("zsl_vat.trend_grouping") || "month",
            openFilterMenu: false,
        });
        onWillStart(async () => {
            await this.loadDashboard();
            this.state.loaded = true;
        });
    }
    async loadDashboard() {
        this.state.data = await this.orm.call("vat.return", "get_dashboard_data", [this.state.trendGrouping]);
    }
    format(value) {
        return new Intl.NumberFormat(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value || 0);
    }
    openReturns() { this.action.doAction("zsl_vat.action_vat_return"); }
    openVds() { this.action.doAction("zsl_vat.action_vds_certificate"); }
    openPeriods() { this.action.doAction("zsl_vat.action_vat_period"); }
    openTreasury() { this.action.doAction("zsl_vat.action_vat_treasury_payment"); }
    openSales() { this.action.doAction("account.action_move_out_invoice_type"); }
    openPurchases() { this.action.doAction("account.action_move_in_invoice_type"); }
    toggleBalanceTrend() {
        this.state.showBalanceTrend = !this.state.showBalanceTrend;
        window.localStorage.setItem("zsl_vat.show_balance_trend", this.state.showBalanceTrend);
    }
    togglePaymentTrend() {
        this.state.showPaymentTrend = !this.state.showPaymentTrend;
        window.localStorage.setItem("zsl_vat.show_payment_trend", this.state.showPaymentTrend);
    }
    toggleFilterMenu(panel) {
        this.state.openFilterMenu = this.state.openFilterMenu === panel ? false : panel;
    }
    async setTrendGrouping(event) {
        const grouping = event.currentTarget.dataset.group;
        const panel = event.currentTarget.dataset.panel;
        this.state.trendGrouping = grouping;
        this.state.openFilterMenu = false;
        // Applying a filter must also reveal the graph it belongs to.
        if (panel === "balance") {
            this.state.showBalanceTrend = true;
            window.localStorage.setItem("zsl_vat.show_balance_trend", true);
        } else {
            this.state.showPaymentTrend = true;
            window.localStorage.setItem("zsl_vat.show_payment_trend", true);
        }
        window.localStorage.setItem("zsl_vat.trend_grouping", grouping);
        await this.loadDashboard();
    }
    async refreshTrend() {
        await this.loadDashboard();
    }
}
registry.category("actions").add("zsl_vat.dashboard", VatDashboard);
