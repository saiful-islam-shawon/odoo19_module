from dateutil.relativedelta import relativedelta

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare
from .attachment_guard import NON_ASSET_ATTACHMENT_DOMAIN, ensure_non_asset_attachments


INPUT_CREDIT_STATUS = [
    ('creditable', 'Creditable'),
    ('non_creditable', 'Non-creditable'),
    ('partial', 'Partially Creditable'),
]


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    # These are a snapshot of the HS-code import calculation.  They are
    # written when the vendor bill is posted, so a later HS tariff amendment
    # cannot alter an already-issued VAT book.
    vat_import_cd_amount = fields.Monetary(string='Import CD', currency_field='currency_id', copy=False, readonly=True)
    vat_import_rd_amount = fields.Monetary(string='Import RD', currency_field='currency_id', copy=False, readonly=True)
    vat_import_sd_amount = fields.Monetary(string='Import SD', currency_field='currency_id', copy=False, readonly=True)
    vat_import_vat_amount = fields.Monetary(string='Import VAT', currency_field='currency_id', copy=False, readonly=True)
    vat_import_ait_amount = fields.Monetary(string='Import AIT', currency_field='currency_id', copy=False, readonly=True)
    vat_import_at_amount = fields.Monetary(string='Import AT', currency_field='currency_id', copy=False, readonly=True)

    vat_input_credit_status = fields.Selection(
        INPUT_CREDIT_STATUS, string='Input VAT Eligibility', default='creditable',
        help='Only the eligible part is included in the VAT return input-tax rebate.'
    )
    vat_partial_credit_percent = fields.Float(string='Eligible %', default=100.0)
    vat_credit_reason = fields.Char(string='Eligibility Reason')
    vat_credit_legal_reference = fields.Char(string='Credit Legal Reference / SRO')
    vat_is_capital_good = fields.Boolean(related='product_id.product_tmpl_id.vat_is_capital_good', readonly=True)
    vat_capital_credit_treatment = fields.Selection([
        ('full', 'Full Credit'), ('deferred', 'Deferred Credit'), ('non_creditable', 'Non-creditable'),
    ], string='Capital Asset Credit Treatment', default='full')
    vat_deferred_months = fields.Integer(string='Deferred Credit Months', default=1)
    vat_po_quantity = fields.Float(string='Ordered / Source Quantity', digits='Product Unit', copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        move_ids = [
            vals.get('move_id')
            for vals in vals_list
            if vals.get('move_id') and 'vat_po_quantity' not in vals
        ]
        refund_move_ids = set(
            self.env['account.move'].browse(move_ids).filtered(lambda m: m.move_type == 'in_refund').ids
        ) if move_ids else set()
        for vals in vals_list:
            if 'vat_po_quantity' not in vals and vals.get('move_id') in refund_move_ids:
                qty = vals.get('quantity', 0.0) or 0.0
                if qty > 0:
                    vals['vat_po_quantity'] = qty
        return super().create(vals_list)

    @api.depends('display_type')
    def _compute_quantity(self):
        in_refund_lines = self.filtered(lambda line: line.move_id.move_type == 'in_refund')
        other_lines = self - in_refund_lines
        if other_lines:
            super(AccountMoveLine, other_lines)._compute_quantity()
        for line in in_refund_lines:
            if line.display_type == 'product':
                line.quantity = line.quantity or 0.0
            else:
                line.quantity = False

    def _validate_vat_return_qty_bounds(self):
        """Ensure in_refund line Return Qty is within [0, Quantity]."""
        rounding = (self.product_uom_id and self.product_uom_id.rounding) or 0.0001
        if float_compare(self.vat_po_quantity or 0.0, 0.0, precision_rounding=rounding) < 0:
            raise ValidationError(_('Quantity cannot be negative.'))
        if float_compare(self.quantity or 0.0, 0.0, precision_rounding=rounding) < 0:
            raise ValidationError(_('Return Qty cannot be less than 0.'))
        if float_compare(self.quantity or 0.0, self.vat_po_quantity or 0.0, precision_rounding=rounding) > 0:
            raise ValidationError(_(
                'Return Qty (%(ret)s) cannot exceed Quantity (%(qty)s) for %(prod)s.',
                ret=self.quantity,
                qty=self.vat_po_quantity,
                prod=self.product_id.display_name or self.name or _('this line'),
            ))

    @api.constrains('quantity', 'vat_po_quantity', 'display_type')
    def _check_vat_return_quantity(self):
        for line in self:
            if (line.move_id.move_type != 'in_refund'
                    or line.display_type not in (False, 'product')
                    or not line.product_id):
                continue
            line._validate_vat_return_qty_bounds()

    @api.onchange('quantity', 'vat_po_quantity')
    def _onchange_vat_return_quantity(self):
        for line in self:
            if (line.move_id.move_type != 'in_refund'
                    or line.display_type not in (False, 'product')
                    or not line.product_id):
                continue
            rounding = (line.product_uom_id and line.product_uom_id.rounding) or 0.0001
            if float_compare(line.quantity or 0.0, 0.0, precision_rounding=rounding) < 0:
                raise ValidationError(_('Return Qty cannot be less than 0.'))
            if (float_compare(line.vat_po_quantity or 0.0, 0.0, precision_rounding=rounding) > 0
                    and float_compare(line.quantity or 0.0, line.vat_po_quantity or 0.0, precision_rounding=rounding) > 0):
                raise ValidationError(_(
                    'Return Qty (%(ret)s) cannot exceed Quantity (%(qty)s).',
                    ret=line.quantity,
                    qty=line.vat_po_quantity,
                ))

    def _uses_hs_tariff_assessment(self):
        """Whether this purchase line carries an import-duty assessment.

        A purchase order can show CD/RD/SD/VAT from its product HS code even
        when the bill was created before the user selected ``Import`` on the
        VAT tab.  Those assessed lines must still carry their SD and VAT into
        the purchase book; otherwise the PO screen and Mushak 6.1 disagree.
        """
        self.ensure_one()
        code = self.product_id.product_tmpl_id.hs_code_id
        return bool(code and any((
            code.cd, code.rd, code.sd, code.vat, code.ait, code.at,
        )))

    def _vat_import_duty_values(self):
        """Return the tariff assessment for one bill line.

        The calculation mirrors the HS-duty preview on the purchase order:
        each configured rate is assessed on the line's basic value.  This
        keeps vendor bill and Mushak 6.1 values identical to the PO.
        """
        self.ensure_one()
        code = self.product_id.product_tmpl_id.hs_code_id
        base = self.price_subtotal if self.display_type == 'product' else 0.0
        cd = base * (code.cd or 0.0)
        rd = base * (code.rd or 0.0)
        return {
            'vat_import_cd_amount': cd,
            'vat_import_rd_amount': rd,
            'vat_import_sd_amount': base * (code.sd or 0.0),
            'vat_import_vat_amount': base * (code.vat or 0.0),
            'vat_import_ait_amount': base * (code.ait or 0.0),
            'vat_import_at_amount': base * (code.at or 0.0),
        }

    @api.onchange('product_id', 'quantity', 'price_unit', 'discount')
    def _onchange_vat_import_duty_values(self):
        for line in self:
            if line.product_id and (
                line.move_id.vat_supply_type == 'import'
                or line._uses_hs_tariff_assessment()
            ):
                line.update(line._vat_import_duty_values())

    @api.onchange('product_id')
    def _onchange_vat_product_credit_policy(self):
        for line in self:
            if line.product_id:
                line.vat_input_credit_status = line.product_id.product_tmpl_id.vat_input_credit
                if line.product_id.product_tmpl_id.vat_is_capital_good:
                    line.vat_capital_credit_treatment = 'full'

    @api.constrains('vat_partial_credit_percent', 'vat_deferred_months', 'vat_capital_credit_treatment')
    def _check_vat_credit_values(self):
        for line in self:
            if not 0 <= line.vat_partial_credit_percent <= 100:
                raise ValidationError(_('Eligible percentage must be between 0 and 100.'))
            if line.vat_capital_credit_treatment == 'deferred' and line.vat_deferred_months < 2:
                raise ValidationError(_('Deferred capital input credit must be spread over at least two months.'))

    def _vat_assessed_duty_values(self):
        """Return posted snapshot duty values or live HS tariff duty preview."""
        self.ensure_one()
        if self.display_type != 'product' or not self.product_id:
            return {}
        move = self.move_id
        if not (move.vat_supply_type == 'import' or self._uses_hs_tariff_assessment()):
            return {}
        # A non-zero posted snapshot is authoritative.  Old posted bills
        # created before this integration have no snapshot, so calculate
        # from the linked HS code as a backward-compatible fallback.
        snapshot = {
            'vat_import_cd_amount': self.vat_import_cd_amount,
            'vat_import_rd_amount': self.vat_import_rd_amount,
            'vat_import_sd_amount': self.vat_import_sd_amount,
            'vat_import_vat_amount': self.vat_import_vat_amount,
            'vat_import_ait_amount': self.vat_import_ait_amount,
            'vat_import_at_amount': self.vat_import_at_amount,
        }
        if move.state == 'posted' and any(snapshot.values()):
            return snapshot
        return self._vat_import_duty_values()

    def _vat_import_duty_total(self):
        """Return total HS duty across CD, RD, SD, VAT, AIT, and AT for one line."""
        self.ensure_one()
        return sum(self._vat_assessed_duty_values().values())

    def _vat_tax_components(self):
        """Return VAT-input and SD amounts from the taxes of one invoice line."""
        self.ensure_one()
        if self.display_type != 'product' or not self.product_id:
            return 0.0, 0.0
        move = self.move_id
        # Import VAT and SD are customs-assessed values, not ordinary vendor
        # invoice taxes.  Use the posted tariff snapshot; while the bill is
        # still a draft, calculate a live preview from its product HS code.
        if move.vat_supply_type == 'import' or self._uses_hs_tariff_assessment():
            values = self._vat_assessed_duty_values()
            return values.get('vat_import_vat_amount', 0.0), values.get('vat_import_sd_amount', 0.0)
        results = self.tax_ids.compute_all(
            self.price_unit * (1 - (self.discount or 0.0) / 100.0), currency=move.currency_id, quantity=self.quantity,
            product=self.product_id, partner=move.partner_id,
        ).get('taxes', [])
        input_tax = sd = 0.0
        product = self.product_id.product_tmpl_id
        for result in results:
            tax = self.env['account.tax'].browse(result['id'])
            tax_date = move.invoice_date or move.date or fields.Date.context_today(self)
            code_domain = []
            if product.vat_hs_code_id:
                code_domain.append(('hs_code_id', '=', product.vat_hs_code_id.id))
            if product.hs_code_id:
                code_domain.append(('zencore_hs_code_id', '=', product.hs_code_id.id))
            if not code_domain:
                continue
            if len(code_domain) == 2:
                code_domain = ['|', *code_domain]
            rules = self.env['vat.tax.rule'].search([
                ('account_tax_id', '=', tax.id),
                ('active', '=', True),
                ('purchase_applicable' if move.move_type.startswith('in_') else 'sale_applicable', '=', True),
                ('date_from', '<=', tax_date),
                '|', ('date_to', '=', False), ('date_to', '>=', tax_date),
                *code_domain,
            ])
            heads = set(rules.mapped('tax_head'))
            # Only explicitly mapped VAT and SD belong in these two figures.
            # Import duties, AIT, AT, VDS, and TDS must not be counted as input VAT.
            if 'vat' in heads:
                input_tax += result['amount']
            elif 'sd' in heads:
                sd += result['amount']
        return input_tax, sd

    def _vat_eligible_input_amount(self):
        self.ensure_one()
        tax_amount, _sd = self._vat_tax_components()
        if self.vat_input_credit_status == 'non_creditable':
            return 0.0
        if self.vat_is_capital_good and self.vat_capital_credit_treatment in ('deferred', 'non_creditable'):
            return 0.0
        if self.vat_input_credit_status == 'partial':
            return tax_amount * self.vat_partial_credit_percent / 100.0
        return tax_amount


class AccountMovePurchaseCompliance(models.Model):
    _inherit = 'account.move'

    vat_supplier_document_number = fields.Char(string='Supplier Mushak 6.3 / Challan No.', copy=False)
    vat_supplier_document_date = fields.Date(string='Supplier Mushak / Challan Date', copy=False)
    vat_supplier_document_file = fields.Binary(string='Supplier Mushak / Challan Copy', copy=False)
    vat_supplier_document_filename = fields.Char(string='Supplier Mushak / Challan Filename', copy=False)
    vat_purchase_order_id = fields.Many2one(
        'purchase.order',
        string='Purchase Order (Supplier Challan Ref)',
        copy=False,
        ondelete='restrict',
    )
    vat_return_picking_ids = fields.Many2many(
        'stock.picking',
        'zsl_vat_move_return_picking_rel',
        'move_id',
        'picking_id',
        string='Return Deliveries',
        copy=False,
        readonly=True,
    )
    vat_supplier_document_id = fields.Many2one(
        'ir.attachment',
        string='Supplier Mushak / Challan Copy (Legacy)',
        copy=False,
        ondelete='set null',
        domain=NON_ASSET_ATTACHMENT_DOMAIN,
    )
    vat_import_declaration_id = fields.Many2one('vat.import.declaration', string='Import Declaration', copy=False, ondelete='restrict')
    vat_reverse_charge_rate = fields.Float(string='Reverse Charge VAT Rate %')
    vat_reverse_charge_amount = fields.Monetary(compute='_compute_vat_reverse_charge', store=True, currency_field='currency_id')
    vat_reverse_charge_payment_id = fields.Many2one('vat.treasury.payment', string='Reverse-charge Treasury Payment', copy=False, ondelete='restrict')
    vat_is_unregistered_purchase = fields.Boolean(compute='_compute_vat_purchase_flags', store=True)
    vat_is_imported_service = fields.Boolean(compute='_compute_vat_purchase_flags', store=True)
    vat_capital_schedule_ids = fields.One2many('vat.capital.credit.schedule', 'move_id', string='Capital Input Credit Schedules')
    total_duty = fields.Monetary(
        string='Total Duty',
        currency_field='currency_id',
        compute='_compute_total_duty',
        store=True,
    )

    @api.depends(
        'move_type', 'state', 'vat_supply_type',
        'invoice_line_ids.display_type', 'invoice_line_ids.product_id',
        'invoice_line_ids.price_subtotal',
        'invoice_line_ids.vat_import_cd_amount', 'invoice_line_ids.vat_import_rd_amount',
        'invoice_line_ids.vat_import_sd_amount', 'invoice_line_ids.vat_import_vat_amount',
        'invoice_line_ids.vat_import_ait_amount', 'invoice_line_ids.vat_import_at_amount',
        'invoice_line_ids.product_id.product_tmpl_id.hs_code_id.cd',
        'invoice_line_ids.product_id.product_tmpl_id.hs_code_id.rd',
        'invoice_line_ids.product_id.product_tmpl_id.hs_code_id.sd',
        'invoice_line_ids.product_id.product_tmpl_id.hs_code_id.vat',
        'invoice_line_ids.product_id.product_tmpl_id.hs_code_id.ait',
        'invoice_line_ids.product_id.product_tmpl_id.hs_code_id.at',
    )
    def _compute_total_duty(self):
        """Compute informational HS duty total on vendor bills and refunds."""
        for move in self:
            if move.move_type not in ('in_invoice', 'in_refund'):
                move.total_duty = 0.0
                continue
            move.total_duty = sum(
                line._vat_import_duty_total()
                for line in move.invoice_line_ids
            )

    @api.depends('partner_id.vat_registration_status', 'move_type', 'invoice_line_ids.product_id.type')
    def _compute_vat_purchase_flags(self):
        for move in self:
            is_purchase = move.move_type in ('in_invoice', 'in_refund')
            move.vat_is_unregistered_purchase = bool(is_purchase and move.partner_id.vat_registration_status == 'unregistered')
            move.vat_is_imported_service = bool(
                is_purchase and move.partner_id.vat_registration_status == 'foreign'
                and any(line.product_id.type == 'service' for line in move.invoice_line_ids if line.display_type == 'product')
            )

    @api.depends('vat_taxable_amount', 'vat_vds_reverse_charge', 'vat_reverse_charge_rate')
    def _compute_vat_reverse_charge(self):
        for move in self:
            move.vat_reverse_charge_amount = (
                abs(move.vat_taxable_amount) * move.vat_reverse_charge_rate / 100.0
                if move.vat_vds_reverse_charge else 0.0
            )

    def _reset_vat_po_data(self):
        """Clear PO-sourced lines and supplier challan metadata on debit notes."""
        self.invoice_line_ids = [Command.clear()]
        self.vat_original_move_id = False
        self.vat_supplier_document_number = False
        self.vat_supplier_document_date = False
        self.vat_supplier_document_file = False
        self.vat_supplier_document_filename = False

    def _sync_supplier_metadata_from_po(self, po):
        """Auto-fill supplier Mushak/challan metadata from the PO's bill or PO fallback."""
        bills = po.invoice_ids.filtered(lambda m: m.move_type == 'in_invoice' and m.state != 'cancel')
        source_bill = (bills.filtered(lambda m: m.state == 'posted') or bills)[:1]
        po_date = po.date_order.date() if po.date_order else fields.Date.context_today(self)
        if source_bill:
            self.vat_original_move_id = source_bill.id
            self.vat_supplier_document_number = (
                source_bill.vat_supplier_document_number
                or source_bill.vat_mushak_number
                or source_bill.name
                or po.name
            )
            self.vat_supplier_document_date = (
                source_bill.vat_supplier_document_date
                or source_bill.invoice_date
                or po_date
            )
            self.vat_supplier_document_file = source_bill.vat_supplier_document_file or False
            self.vat_supplier_document_filename = source_bill.vat_supplier_document_filename or False
            return
        self.vat_original_move_id = False
        self.vat_supplier_document_number = po.name
        self.vat_supplier_document_date = po_date
        self.vat_supplier_document_file = False
        self.vat_supplier_document_filename = False

    @api.onchange('vat_purchase_order_id')
    def _onchange_vat_purchase_order_id(self):
        """Load PO lines and supplier challan metadata onto Vendor Debit Notes."""
        for move in self:
            if move.move_type != 'in_refund':
                continue
            po = move.vat_purchase_order_id
            if not po:
                move._reset_vat_po_data()
                continue
            if po.currency_id and move.currency_id != po.currency_id:
                move.currency_id = po.currency_id
            if po.fiscal_position_id:
                move.fiscal_position_id = po.fiscal_position_id
            move.invoice_origin = po.name
            move.invoice_line_ids = [Command.clear()]
            new_lines = self.env['account.move.line']
            for po_line in po.order_line:
                line_vals = po_line._prepare_account_move_line(move=move)
                if po_line.display_type in (False, 'product'):
                    line_vals['vat_po_quantity'] = po_line.product_qty
                    line_vals['quantity'] = 0.0
                new_lines += self.env['account.move.line'].new(line_vals)
            move.invoice_line_ids = new_lines
            for inv_line in move.invoice_line_ids:
                if inv_line.display_type in (False, 'product'):
                    inv_line.quantity = 0.0
            move._sync_supplier_metadata_from_po(po)

    @api.onchange('partner_id')
    def _onchange_partner_reset_vat_po(self):
        """Clear selected PO, lines, and supplier metadata when Vendor changes on Debit Notes."""
        for move in self:
            if move.move_type != 'in_refund':
                continue
            if move.vat_purchase_order_id or move.invoice_line_ids or move.vat_original_move_id:
                move.vat_purchase_order_id = False
                move._reset_vat_po_data()

    @api.onchange('partner_id', 'invoice_line_ids')
    def _onchange_vat_reverse_charge_rate(self):
        for move in self:
            if move.vat_is_unregistered_purchase or move.vat_is_imported_service:
                move.vat_vds_reverse_charge = True
                if not move.vat_reverse_charge_rate:
                    tax_rates = move.invoice_line_ids.mapped('tax_ids').mapped('amount')
                    move.vat_reverse_charge_rate = max(tax_rates) if tax_rates else 0.0

    @api.onchange('vat_supply_type')
    def _onchange_vat_import_duties(self):
        for move in self:
            if move.vat_supply_type == 'import':
                for line in move.invoice_line_ids.filtered(lambda item: item.display_type == 'product' and item.product_id):
                    line.update(line._vat_import_duty_values())

    def _snapshot_vat_import_duties(self):
        for move in self.filtered(lambda item: item.move_type in ('in_invoice', 'in_refund')):
            assessed_lines = move.invoice_line_ids.filtered(
                lambda item: item.display_type == 'product' and item.product_id and (
                    move.vat_supply_type == 'import' or item._uses_hs_tariff_assessment()
                )
            )
            for line in assessed_lines:
                line.write(line._vat_import_duty_values())

    def _validate_in_refund_return_quantities(self):
        """Validate Return Qty bounds and ensure at least one returned line before posting."""
        for move in self.filtered(lambda item: item.move_type == 'in_refund'):
            product_lines = move.invoice_line_ids.filtered(
                lambda line: line.display_type in (False, 'product') and line.product_id
            )
            if not product_lines:
                continue
            has_return_qty = False
            for line in product_lines:
                line._validate_vat_return_qty_bounds()
                rounding = (line.product_uom_id and line.product_uom_id.rounding) or 0.0001
                if float_compare(line.quantity or 0.0, 0.0, precision_rounding=rounding) > 0:
                    has_return_qty = True
            if not has_return_qty:
                raise ValidationError(_('Enter a Return Qty greater than 0 for at least one product before confirming this purchase return.'))

    def _finalize_return_picking(self, picking):
        """Mark planned return move quantities as done and validate the picking."""
        for sm in picking.move_ids.filtered(lambda m: m.state not in ('done', 'cancel')):
            if not sm.quantity:
                sm.quantity = sm.product_uom_qty
            sm.picked = True
        picking.with_context(skip_backorder=True).button_validate()

    def _create_receipt_returns_for_move(self, move, remaining_by_line):
        """Create and validate standard stock.return.picking transfers from linked PO receipts."""
        created_pickings = self.env['stock.picking']
        po = move.vat_purchase_order_id
        if not po:
            return created_pickings
        done_receipts = po.picking_ids.filtered(
            lambda p: p.state == 'done' and p.picking_type_id.code == 'incoming'
        ).sorted('id', reverse=True)
        for receipt in done_receipts:
            if not any(qty > 0 for qty in remaining_by_line.values()):
                break
            wizard = self.env['stock.return.picking'].with_context(
                active_id=receipt.id,
                active_ids=receipt.ids,
                active_model='stock.picking',
            ).create({'picking_id': receipt.id})
            has_selected = False
            for wiz_line in wizard.product_return_moves:
                src_move = wiz_line.move_id
                returned_done = sum(
                    rm.quantity
                    for rm in src_move.returned_move_ids.filtered(lambda m: m.state == 'done')
                )
                available_to_return = max(0.0, (src_move.quantity or 0.0) - returned_done)
                if float_compare(available_to_return, 0.0, precision_rounding=src_move.product_uom.rounding or 0.0001) <= 0:
                    continue
                for inv_line in move.invoice_line_ids.filtered(lambda l: l.id in remaining_by_line and remaining_by_line[l.id] > 0):
                    matches_po_line = src_move.purchase_line_id and inv_line.purchase_line_id == src_move.purchase_line_id
                    matches_product = not src_move.purchase_line_id and inv_line.product_id == wiz_line.product_id
                    if not (matches_po_line or matches_product):
                        continue
                    rem_in_move_uom = inv_line.product_uom_id._compute_quantity(
                        remaining_by_line[inv_line.id], src_move.product_uom
                    )
                    take_in_move_uom = min(rem_in_move_uom, available_to_return)
                    if float_compare(take_in_move_uom, 0.0, precision_rounding=src_move.product_uom.rounding or 0.0001) <= 0:
                        continue
                    wiz_line.quantity = (wiz_line.quantity or 0.0) + take_in_move_uom
                    available_to_return -= take_in_move_uom
                    taken_in_inv_uom = src_move.product_uom._compute_quantity(
                        take_in_move_uom, inv_line.product_uom_id
                    )
                    remaining_by_line[inv_line.id] = max(0.0, remaining_by_line[inv_line.id] - taken_in_inv_uom)
                    has_selected = True
                    if float_compare(available_to_return, 0.0, precision_rounding=src_move.product_uom.rounding or 0.0001) <= 0:
                        break
            if not has_selected:
                continue
            return_picking = wizard._create_return()
            return_picking.origin = move.name
            if move.vat_unit_id and not return_picking.vat_unit_id:
                return_picking.vat_unit_id = move.vat_unit_id.id
            self._finalize_return_picking(return_picking)
            created_pickings |= return_picking
        return created_pickings

    def _create_direct_return_picking_for_move(self, move, remaining_by_line):
        """Create and validate an outgoing return picking when no receipt covers the returned qty."""
        lines_to_ship = move.invoice_line_ids.filtered(
            lambda l: l.id in remaining_by_line
            and float_compare(remaining_by_line[l.id], 0.0, precision_rounding=(l.product_uom_id.rounding or 0.0001)) > 0
        )
        if not lines_to_ship:
            return self.env['stock.picking']
        warehouse = self.env['stock.warehouse'].search([('company_id', '=', move.company_id.id)], limit=1)
        if not warehouse:
            raise ValidationError(_('Configure a warehouse for company %s before returning inventory.') % move.company_id.display_name)
        picking_type = warehouse.in_type_id.return_picking_type_id or warehouse.out_type_id
        src_loc = picking_type.default_location_src_id or warehouse.lot_stock_id
        dest_loc = (
            move.partner_id.property_stock_supplier
            or self.env.ref('stock.stock_location_suppliers', raise_if_not_found=False)
            or picking_type.default_location_dest_id
        )
        move_vals = []
        for line in lines_to_ship:
            vals = {
                'product_id': line.product_id.id,
                'product_uom_qty': remaining_by_line[line.id],
                'product_uom': line.product_uom_id.id,
                'location_id': src_loc.id,
                'location_dest_id': dest_loc.id,
                'picking_type_id': picking_type.id,
                'warehouse_id': warehouse.id,
                'company_id': move.company_id.id,
                'partner_id': move.partner_id.id,
                'origin': move.name,
            }
            if line.purchase_line_id:
                vals['purchase_line_id'] = line.purchase_line_id.id
            move_vals.append((0, 0, vals))
        picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'partner_id': move.partner_id.id,
            'location_id': src_loc.id,
            'location_dest_id': dest_loc.id,
            'origin': move.name,
            'company_id': move.company_id.id,
            'vat_unit_id': move.vat_unit_id.id if move.vat_unit_id else False,
            'move_ids': move_vals,
        })
        picking.action_confirm()
        picking.action_assign()
        self._finalize_return_picking(picking)
        return picking

    def _vat_create_and_validate_return_pickings(self):
        """Execute standard Odoo return stock pickings when confirming in_refund debit notes."""
        for move in self.filtered(
            lambda m: m.move_type == 'in_refund'
            and m.state == 'posted'
            and not m.vat_return_picking_ids.filtered(lambda p: p.state != 'cancel')
        ):
            storable_lines = move.invoice_line_ids.filtered(
                lambda l: l.display_type in (False, 'product')
                and l.product_id.is_storable
                and float_compare(l.quantity or 0.0, 0.0, precision_rounding=(l.product_uom_id.rounding or 0.0001)) > 0
            )
            if not storable_lines:
                continue
            remaining_by_line = {line.id: line.quantity for line in storable_lines}
            clean_ctx = {k: v for k, v in move.env.context.items() if not k.startswith('default_')}
            clean_move = move.with_env(move.env(context=clean_ctx))
            created_pickings = clean_move._create_receipt_returns_for_move(clean_move, remaining_by_line)
            created_pickings |= clean_move._create_direct_return_picking_for_move(clean_move, remaining_by_line)
            if created_pickings:
                move.vat_return_picking_ids = [Command.set(created_pickings.ids)]

    def action_post(self):
        # Validate Return Qty bounds and freeze assessed duty values before posting.
        self._validate_in_refund_return_quantities()
        self._snapshot_vat_import_duties()
        res = super().action_post()
        self._vat_create_and_validate_return_pickings()
        return res

    def _vat_validate_purchase_compliance(self):
        for move in self.filtered(lambda item: item.move_type in ('in_invoice', 'in_refund')):
            taxable_lines = move.invoice_line_ids.filtered(lambda line: line.display_type == 'product' and line.product_id)
            if move.move_type == 'in_refund':
                returned = taxable_lines.filtered(lambda line: (line.quantity or 0.0) > 0)
                if returned:
                    taxable_lines = returned
            if not taxable_lines:
                continue
            if move.vat_supply_type == 'import' and not (move.vat_import_bill_of_entry and move.vat_import_bill_date):
                raise ValidationError(_('Enter the Bill of Entry number and date before posting an import purchase bill.'))
            if move.partner_id.vat_registration_status == 'registered' and move.vat_supply_type != 'import':
                if not move.partner_id.vat_bin:
                    raise ValidationError(_('A registered supplier must have a VAT BIN before its bill can be posted.'))
                if not move.vat_supplier_document_number or not move.vat_supplier_document_date:
                    raise ValidationError(_('Enter the supplier Mushak 6.3/challan number and date before posting a purchase bill.'))
            for line in taxable_lines:
                product = line.product_id.product_tmpl_id
                if not (product.hs_code_id or product.vat_hs_code_id):
                    raise ValidationError(_('%s has no HS/service code.') % product.display_name)
                if (line.vat_input_credit_status in ('creditable', 'partial')
                        and not (move.vat_supplier_document_file or move.vat_supplier_document_id)
                        and move.partner_id.vat_registration_status == 'registered'
                        and move.vat_supply_type != 'import'):
                    raise ValidationError(_('Attach the supplier Mushak/challan copy before claiming input VAT.'))
            if move.move_type == 'in_refund':
                if not move.vat_adjustment_reason:
                    raise ValidationError(_('Enter the reason for the purchase return/debit note.'))
            if (move.vat_is_unregistered_purchase or move.vat_is_imported_service) and move.vat_vds_reverse_charge:
                if move.vat_reverse_charge_rate <= 0:
                    raise ValidationError(_('Set a positive reverse-charge VAT rate for this purchase.'))

    @api.constrains('vat_supplier_document_id')
    def _check_vat_supplier_document_attachment(self):
        ensure_non_asset_attachments(self, ('vat_supplier_document_id',))

    def _vat_create_capital_credit_schedules(self):
        Schedule = self.env['vat.capital.credit.schedule']
        for move in self.filtered(lambda item: item.move_type == 'in_invoice' and item.state == 'posted'):
            for line in move.invoice_line_ids.filtered(lambda item: item.display_type == 'product' and item.vat_is_capital_good and item.vat_capital_credit_treatment == 'deferred'):
                if not Schedule.search_count([('move_line_id', '=', line.id)]):
                    tax_amount, _sd = line._vat_tax_components()
                    credit = tax_amount * (line.vat_partial_credit_percent / 100.0 if line.vat_input_credit_status == 'partial' else 1.0)
                    if credit:
                        Schedule.create({
                            'move_id': move.id, 'move_line_id': line.id, 'company_id': move.company_id.id,
                            'unit_id': move.vat_unit_id.id, 'product_id': line.product_id.id,
                            'total_credit_amount': credit, 'deferred_months': line.vat_deferred_months,
                            'start_date': move.invoice_date or fields.Date.context_today(self),
                            'legal_reference': line.vat_credit_legal_reference,
                        }).action_confirm()


class VatImportDeclaration(models.Model):
    _name = 'vat.import.declaration'
    _description = 'VAT Import / Bill of Entry'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'bill_of_entry_date desc, id desc'

    name = fields.Char(required=True, default=lambda self: _('New'), readonly=True, copy=False)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    unit_id = fields.Many2one('vat.unit', required=True, domain="[('company_id', '=', company_id)]")
    purchase_order_id = fields.Many2one('purchase.order', string='Purchase Order', ondelete='restrict')
    vendor_bill_id = fields.Many2one('account.move', string='Vendor Bill', domain="[('move_type', '=', 'in_invoice'), ('company_id', '=', company_id)]", ondelete='restrict')
    landed_cost_id = fields.Many2one('stock.landed.cost', string='Landed Cost', domain="[('company_id', '=', company_id)]", ondelete='restrict')
    bill_of_entry_number = fields.Char(required=True, copy=False)
    bill_of_entry_date = fields.Date(required=True)
    assessable_value = fields.Monetary(required=True, currency_field='currency_id')
    cd_amount = fields.Monetary(string='CD', currency_field='currency_id')
    rd_amount = fields.Monetary(string='RD', currency_field='currency_id')
    sd_amount = fields.Monetary(string='SD', currency_field='currency_id')
    vat_amount = fields.Monetary(string='Import VAT', currency_field='currency_id')
    at_amount = fields.Monetary(string='Advance Tax (AT)', currency_field='currency_id')
    ait_amount = fields.Monetary(string='AIT', currency_field='currency_id')
    customs_payment_reference = fields.Char(string='Customs Payment / Challan Reference')
    customs_evidence_file = fields.Binary(string='Bill of Entry / Customs Evidence', copy=False)
    customs_evidence_filename = fields.Char(string='Bill of Entry / Customs Evidence Filename', copy=False)
    customs_evidence_id = fields.Many2one(
        'ir.attachment',
        string='Bill of Entry / Customs Evidence (Legacy)',
        copy=False,
        ondelete='set null',
        domain=NON_ASSET_ATTACHMENT_DOMAIN,
    )
    state = fields.Selection([('draft', 'Draft'), ('confirmed', 'Confirmed'), ('cancelled', 'Cancelled')], default='draft', tracking=True)
    currency_id = fields.Many2one(related='company_id.currency_id')

    _bill_of_entry_unique = models.Constraint(
        'UNIQUE(company_id, bill_of_entry_number)',
        'Bill of Entry number must be unique per company.',
    )

    @api.constrains('customs_evidence_id')
    def _check_customs_evidence_attachment(self):
        ensure_non_asset_attachments(self, ('customs_evidence_id',))

    @api.constrains('assessable_value', 'cd_amount', 'rd_amount', 'sd_amount', 'vat_amount', 'at_amount', 'ait_amount')
    def _check_import_amounts(self):
        for record in self:
            if any(amount < 0 for amount in (record.assessable_value, record.cd_amount, record.rd_amount, record.sd_amount, record.vat_amount, record.at_amount, record.ait_amount)):
                raise ValidationError(_('Import assessable value and customs duties cannot be negative.'))

    def action_confirm(self):
        for record in self:
            if not (record.customs_evidence_file or record.customs_evidence_id):
                raise UserError(_('Attach the Bill of Entry/customs evidence before confirmation.'))
            if not (record.purchase_order_id or record.vendor_bill_id or record.landed_cost_id):
                raise UserError(_('Link the import to a purchase order, vendor bill, or landed cost.'))
            if record.vendor_bill_id:
                record.vendor_bill_id.write({
                    'vat_supply_type': 'import', 'vat_import_bill_of_entry': record.bill_of_entry_number,
                    'vat_import_bill_date': record.bill_of_entry_date,
                })
            if record.landed_cost_id:
                record.landed_cost_id.write({'vat_import_reference': record.bill_of_entry_number, 'vat_unit_id': record.unit_id.id})
                existing_types = record.landed_cost_id.vat_creditable_tax_line_ids.mapped('tax_type')
                values = []
                evidence_vals = {
                    'evidence_file': record.customs_evidence_file,
                    'evidence_filename': record.customs_evidence_filename,
                    'evidence_id': record.customs_evidence_id.id,
                }
                if record.vat_amount and 'vat' not in existing_types:
                    values.append((0, 0, {'tax_type': 'vat', 'amount': record.vat_amount, 'bill_of_entry': record.bill_of_entry_number, **evidence_vals}))
                if record.at_amount and 'at' not in existing_types:
                    values.append((0, 0, {'tax_type': 'at', 'amount': record.at_amount, 'bill_of_entry': record.bill_of_entry_number, **evidence_vals}))
                if values:
                    record.landed_cost_id.write({'vat_creditable_tax_line_ids': values})
            record.name = record.name if record.name != _('New') else self.env['ir.sequence'].next_by_code('zsl_vat.import_declaration') or _('New')
            record.state = 'confirmed'


class VatCapitalCreditSchedule(models.Model):
    _name = 'vat.capital.credit.schedule'
    _description = 'Capital Asset Input VAT Credit Schedule'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'start_date desc, id desc'

    name = fields.Char(required=True, default=lambda self: _('New'), readonly=True, copy=False)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    unit_id = fields.Many2one('vat.unit', domain="[('company_id', '=', company_id)]")
    move_id = fields.Many2one('account.move', required=True, ondelete='restrict')
    move_line_id = fields.Many2one('account.move.line', required=True, ondelete='restrict')
    product_id = fields.Many2one('product.product', required=True, ondelete='restrict')
    total_credit_amount = fields.Monetary(required=True, currency_field='currency_id')
    deferred_months = fields.Integer(required=True, default=2)
    start_date = fields.Date(required=True)
    legal_reference = fields.Char()
    line_ids = fields.One2many('vat.capital.credit.schedule.line', 'schedule_id', copy=False)
    state = fields.Selection([('draft', 'Draft'), ('confirmed', 'Confirmed'), ('cancelled', 'Cancelled')], default='draft', tracking=True)
    currency_id = fields.Many2one(related='company_id.currency_id')

    _capital_schedule_line_unique = models.Constraint('UNIQUE(move_line_id)', 'Only one capital input credit schedule is allowed for an invoice line.')

    def action_confirm(self):
        for schedule in self:
            if schedule.deferred_months < 2 or schedule.total_credit_amount <= 0:
                raise UserError(_('A deferred credit schedule needs a positive amount and at least two months.'))
            if not schedule.line_ids:
                amount = round(schedule.total_credit_amount / schedule.deferred_months, 2)
                remaining = schedule.total_credit_amount
                lines = []
                for index in range(schedule.deferred_months):
                    installment = remaining if index == schedule.deferred_months - 1 else amount
                    lines.append((0, 0, {'scheduled_date': schedule.start_date + relativedelta(months=index), 'amount': installment}))
                    remaining -= installment
                schedule.write({'line_ids': lines})
            schedule.write({
                'name': schedule.name if schedule.name != _('New') else self.env['ir.sequence'].next_by_code('zsl_vat.capital_credit') or _('New'),
                'state': 'confirmed',
            })


class VatCapitalCreditScheduleLine(models.Model):
    _name = 'vat.capital.credit.schedule.line'
    _description = 'Capital Asset Input VAT Credit Installment'
    _order = 'scheduled_date, id'

    schedule_id = fields.Many2one('vat.capital.credit.schedule', required=True, ondelete='cascade')
    scheduled_date = fields.Date(required=True)
    amount = fields.Monetary(required=True, currency_field='currency_id')
    return_id = fields.Many2one('vat.return', readonly=True, ondelete='restrict')
    state = fields.Selection([('pending', 'Pending'), ('claimed', 'Claimed'), ('cancelled', 'Cancelled')], default='pending', required=True)
    currency_id = fields.Many2one(related='schedule_id.currency_id')

