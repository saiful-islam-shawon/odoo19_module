from odoo import _, fields, models
from odoo.exceptions import UserError
from odoo.addons.zsl_vat.models.mushak_report import mushak_report_action


class VatBookWizard(models.TransientModel):
    _name = 'vat.book.wizard'
    _description = 'VAT Book Print Wizard'

    date_mode = fields.Selection(
        [('period', 'Period (Date Range)'), ('single', 'Single Date')],
        string='Print By', required=True, default='period')
    period_id = fields.Many2one(
        'vat.period', required=False,
        default=lambda self: self.env['vat.period'].search([('company_id', '=', self.env.company.id), ('state', '=', 'open')], order='date_start desc', limit=1))
    report_date = fields.Date(string='Date', default=fields.Date.context_today)
    warehouse_id = fields.Many2one('stock.warehouse', string='Warehouse', domain="[('company_id', '=', company_id)]")
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)
    invoice_id = fields.Many2one(
        'account.move', string='Tax Invoice',
        domain="[('company_id', '=', company_id), ('move_type', '=', 'out_invoice'), ('state', '=', 'posted')]")
    stock_register_id = fields.Many2one(
        'vat.stock.register', string='Stock Register',
        domain="[('company_id', '=', company_id), ('state', 'in', ('generated', 'locked'))]")
    transfer_picking_id = fields.Many2one(
        'stock.picking', string='Transfer Challan',
        domain="[('company_id', '=', company_id), ('state', '=', 'done'), ('picking_type_id.code', '=', 'internal'), ('vat_challan_type', '=', 'transfer')]")
    book_type = fields.Selection([
        ('purchase', 'Purchase Book (Mushak 6.1)'),
        ('sales', 'Sales Book (Mushak 6.2)'),
        ('stock_register', 'Stock Register (Mushak 6.2.1)'),
        ('invoice', 'Tax Invoice (Mushak 6.3)'),
        ('transfer', 'Transfer Challan (Mushak 6.5)'),
        ('high_value', 'High-Value Transactions (Mushak 6.10)'),
    ], required=True, default='sales')

    def _date_range(self):
        """Dates printed on the book: (date_from, date_to)."""
        self.ensure_one()
        if self.date_mode == 'single':
            if not self.report_date:
                raise UserError(_('Select the date to print.'))
            return self.report_date, self.report_date
        if not self.period_id:
            raise UserError(_('Select a VAT period.'))
        return self.period_id.date_start, self.period_id.date_end

    def _ledger_start(self):
        """Running ledgers (6.1/6.2) must start at the period start so a
        single-day print still carries the correct opening balance."""
        self.ensure_one()
        date_from, __ = self._date_range()
        if self.date_mode == 'period':
            return date_from
        period = self.env['vat.period'].search([
            ('company_id', '=', self.company_id.id),
            ('date_start', '<=', date_from), ('date_end', '>=', date_from),
        ], limit=1)
        return period.date_start if period else date_from.replace(day=1)

    def _line_warehouse(self, line):
        """Warehouse of the order that generated an invoice line."""
        sale_orders = line.sale_line_ids.order_id
        if sale_orders:
            return sale_orders[:1].warehouse_id
        purchase = line.purchase_line_id.order_id
        if purchase:
            return purchase.picking_type_id.warehouse_id
        return self.env['stock.warehouse']

    def _lines(self, move):
        """Product lines of ``move`` that belong to the selected warehouse."""
        lines = move.invoice_line_ids.filtered(lambda item: item.display_type == 'product')
        if not self.warehouse_id:
            return lines
        single_warehouse = self.env['stock.warehouse'].search_count([('company_id', '=', self.company_id.id)]) == 1

        def belongs(line):
            warehouse = self._line_warehouse(line)
            # Manual invoice lines have no order; they can only be assigned
            # when the company has one warehouse.
            return warehouse == self.warehouse_id if warehouse else single_warehouse
        return lines.filtered(belongs)

    def _moves(self, date_from=None, date_to=None):
        self.ensure_one()
        range_from, range_to = self._date_range()
        date_from = date_from or range_from
        date_to = date_to or range_to
        domain = [('company_id', '=', self.company_id.id), ('state', '=', 'posted'), ('invoice_date', '>=', date_from), ('invoice_date', '<=', date_to)]
        move_types = (
            ('in_invoice', 'in_refund') if self.book_type == 'purchase'
            else ('out_invoice',) if self.book_type == 'invoice'
            else ('in_invoice', 'in_refund', 'out_invoice', 'out_refund') if self.book_type == 'high_value'
            else ('out_invoice', 'out_refund')
        )
        domain.append(('move_type', 'in', move_types))
        moves = self.env['account.move'].search(domain, order='invoice_date, name')
        # Mushak 6.10 is a company-level high-value transaction report.
        # A manually entered vendor bill normally has no purchase order (and
        # therefore no warehouse) to link it to.  Applying the optional
        # warehouse filter here silently omits such qualifying bills.
        if self.warehouse_id and self.book_type != 'high_value':
            moves = moves.filtered(lambda move: self._lines(move))
        return moves.filtered('vat_is_high_value') if self.book_type == 'high_value' else moves

    def _mushak_610_data(self):
        """Prepare Mushak 6.10 QWeb data preserving existing high-value logic."""
        self.ensure_one()
        company = self.company_id or self.env.company
        all_moves = self._moves()
        purchases = all_moves.filtered(lambda move: move.move_type in ('in_invoice', 'in_refund'))
        sales = all_moves.filtered(lambda move: move.move_type in ('out_invoice', 'out_refund'))

        def build_rows(moves):
            rows = []
            for index, move in enumerate(moves, 1):
                doc_date = move.invoice_date or move.date
                address = ' '.join((move.partner_id.contact_address or '').split())
                rows.append({
                    'serial': str(index),
                    'challan_no': (
                        move.vat_mushak_number
                        or move.vat_supplier_document_number
                        or move.name
                        or ''
                    ).strip(),
                    'issue_date': doc_date.strftime('%d-%m-%Y') if doc_date else '',
                    'amount': float(move.amount_total or 0.0),
                    'partner_name': (move.partner_id.name or '').strip(),
                    'partner_address': address,
                    'partner_bin': (move.partner_id.vat_bin or '').strip(),
                })
            return rows

        return {
            'company_name': (company.vat_legal_name or company.name or '').strip(),
            'company_bin': (company.vat_bin or '').strip(),
            'purchases': build_rows(purchases),
            'sales': build_rows(sales),
            'signatory_name': (getattr(company, 'vat_authorised_person_name', '') or '').strip(),
            'print_date': fields.Date.context_today(self).strftime('%d-%m-%Y'),
        }

    def action_print(self):
        self.ensure_one()
        if self.book_type == 'stock_register':
            if not self.stock_register_id:
                raise UserError(_('Select the generated stock register to print Mushak 6.2.1.'))
            action = self.stock_register_id.action_print_stock_register()
            action['close_on_report_download'] = True
            return action

        if self.book_type == 'invoice':
            if not self.invoice_id:
                raise UserError(_('Select the posted customer invoice for which you want to print Mushak 6.3.'))
            action = self.env.ref('zsl_vat.action_report_mushak_63').report_action(self.invoice_id)
            action['close_on_report_download'] = True
            return action

        if self.book_type == 'transfer':
            if not self.transfer_picking_id:
                raise UserError(_('Select the completed internal transfer to print Mushak 6.5.'))
            action = self.transfer_picking_id.action_print_vat_challan()
            action['close_on_report_download'] = True
            return action

        qweb_forms = {'purchase': '6.1', 'sales': '6.2', 'high_value': '6.10'}
        if self.book_type in qweb_forms:
            return mushak_report_action(self, qweb_forms[self.book_type])
        raise UserError(_('Unsupported VAT book type: %s') % self.book_type)
