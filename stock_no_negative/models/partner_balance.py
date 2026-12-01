from collections import defaultdict

from odoo import api, fields, models


class PartnerBalanceMixin(models.AbstractModel):
    """Mixin providing the partner's Partner Ledger total posted balance."""

    _name = "stock_no_negative.partner.balance.mixin"
    _description = "Partner Balance Mixin"

    partner_balance_currency_id = fields.Many2one(
        comodel_name="res.currency",
        string="Partner Balance Currency",
        compute="_compute_partner_balance_currency_id",
        readonly=True,
    )
    partner_balance = fields.Monetary(
        string="Partner Balance",
        compute="_compute_partner_balance",
        currency_field="partner_balance_currency_id",
        readonly=True,
    )

    @api.depends(lambda self: ["company_id"] if "company_id" in self._fields else [])
    def _compute_partner_balance_currency_id(self):
        """Resolve the company currency used to display Partner Balance."""
        for record in self:
            company = record.company_id if "company_id" in record._fields else False
            record.partner_balance_currency_id = (company or self.env.company).currency_id

    @api.depends(
        lambda self: [f for f in ("partner_id", "company_id") if f in self._fields]
    )
    def _compute_partner_balance(self):
        """Compute cumulative posted balance on Trade Partners accounts."""
        records_by_company = defaultdict(list)
        for record in self:
            partner = record.partner_id if "partner_id" in record._fields else False
            if not partner:
                record.partner_balance = 0.0
                continue
            company = (
                record.company_id
                if "company_id" in record._fields and record.company_id
                else self.env.company
            )
            records_by_company[company].append(record)

        for company, records in records_by_company.items():
            partner_ids = list({
                rec.partner_id.commercial_partner_id.id for rec in records
            })
            # Bypass account.move.line record rules (e.g. purchase user bill-only
            # rule) so all posted trade partner entries match Partner Ledger.
            grouped = self.env["account.move.line"].sudo()._read_group(
                domain=[
                    ("parent_state", "=", "posted"),
                    (
                        "account_id.account_type",
                        "in",
                        ("asset_receivable", "liability_payable"),
                    ),
                    ("partner_id", "in", partner_ids),
                    ("company_id", "child_of", company.id),
                ],
                groupby=["partner_id"],
                aggregates=["balance:sum"],
            )
            balance_by_partner = {
                partner.id: balance for partner, balance in grouped
            }
            for rec in records:
                commercial_id = rec.partner_id.commercial_partner_id.id
                rec.partner_balance = balance_by_partner.get(commercial_id, 0.0)


class SaleOrder(models.Model):
    """Extend Sales Orders with Partner Balance display."""

    _name = "sale.order"
    _inherit = ["sale.order", "stock_no_negative.partner.balance.mixin"]


class PurchaseOrder(models.Model):
    """Extend Purchase Orders with Partner Balance display."""

    _name = "purchase.order"
    _inherit = ["purchase.order", "stock_no_negative.partner.balance.mixin"]


class AccountMove(models.Model):
    """Extend Customer Invoices and Vendor Bills with Partner Balance display."""

    _name = "account.move"
    _inherit = ["account.move", "stock_no_negative.partner.balance.mixin"]


class AccountPayment(models.Model):
    """Extend Customer and Vendor Payments with Partner Balance display."""

    _name = "account.payment"
    _inherit = ["account.payment", "stock_no_negative.partner.balance.mixin"]
