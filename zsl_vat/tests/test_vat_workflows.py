from base64 import b64encode
from datetime import date

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase


class TestVatWorkflows(TransactionCase):
    """Regression coverage for the SRS workflows added beyond the basic checks."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.partner = cls.env['res.partner'].create({'name': 'VAT Workflow Customer'})
        cls.service = cls.env['product.product'].create({
            'name': 'VAT Workflow Service', 'type': 'service', 'list_price': 1000.0,
        })
        cls.period = cls.env['vat.period'].create({
            'company_id': cls.company.id,
            'date_start': date(2026, 1, 1),
            'date_end': date(2026, 1, 31),
        })
        cls.unit = cls.env['vat.unit'].create({
            'name': 'VAT Workflow Unit', 'code': 'VAT-WORKFLOW',
            'company_id': cls.company.id, 'registration_scope': 'sub_location',
            'address': 'Test address',
        })

    def test_cross_application_models_and_fields_exist(self):
        for model in (
            'vat.account.mapping', 'vat.reconciliation', 'vat.input.apportionment',
            'vat.production.valuation', 'vat.service.plan', 'vat.timesheet.billing',
            'vat.nbr.connector', 'vat.compliance.checklist',
        ):
            self.assertIn(model, self.env.registry)
        self.assertIn('vat_mushak_number', self.env['pos.order']._fields)
        self.assertIn('vat_timesheet_billing_id', self.env['account.analytic.line']._fields)

    def test_recurring_service_plan_creates_draft_vat_invoice(self):
        plan = self.env['vat.service.plan'].create({
            'name': 'January service plan', 'partner_id': self.partner.id,
            'product_id': self.service.id, 'quantity': 2,
            'price_unit': 750, 'start_date': date(2026, 1, 1),
            'next_invoice_date': date(2026, 1, 31),
        })
        plan.action_activate()
        action = plan.action_create_invoice()
        invoice = self.env['account.move'].browse(action['domain'][0][2][0])
        self.assertEqual(invoice.move_type, 'out_invoice')
        self.assertEqual(invoice.vat_service_plan_id, plan)
        self.assertEqual(invoice.vat_supply_stage, 'periodic')
        self.assertEqual(invoice.amount_untaxed, 1500)
        self.assertEqual(plan.next_invoice_date, date(2026, 2, 28))

    def test_custom_input_tax_apportionment_percentage(self):
        record = self.env['vat.input.apportionment'].create({
            'company_id': self.company.id, 'period_id': self.period.id,
            'method': 'custom', 'approved_percent': 65,
        })
        self.assertEqual(record.eligible_percent, 65)
        record.action_calculate()
        self.assertEqual(record.state, 'calculated')

    def test_nbr_payload_is_created_for_approved_return(self):
        vat_return = self.env['vat.return'].create({
            'company_id': self.company.id, 'period_id': self.period.id,
        })
        vat_return.write({'state': 'approved'})
        vat_return.action_prepare_nbr_payload()
        self.assertEqual(vat_return.nbr_submission_status, 'prepared')
        self.assertIn('Mushak 9.1', vat_return.nbr_submission_payload)

    def test_compliance_checklist_requires_evidence(self):
        checklist = self.env['vat.compliance.checklist'].create({
            'company_id': self.company.id,
            'line_ids': [(0, 0, {
                'requirement_code': 'FR-76', 'requirement': 'NBR payload and acknowledgement',
                'status': 'passed', 'evidence_note': 'Automated regression test',
            })],
        })
        checklist.action_evaluate()
        self.assertEqual(checklist.state, 'passed')

    def test_issued_invoice_is_immutable_and_cancellation_is_approved(self):
        income_account = self.env['account.account'].search([
            ('company_ids', 'in', self.company.id), ('account_type', '=', 'income'),
        ], limit=1)
        self.assertTrue(income_account, 'The test company needs an income account.')
        self.service.product_tmpl_id.property_account_income_id = income_account
        invoice = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.partner.id,
            'invoice_date': date(2026, 1, 15),
            'invoice_line_ids': [(0, 0, {
                'product_id': self.service.id, 'name': self.service.name,
                'quantity': 1, 'price_unit': 1000, 'account_id': income_account.id,
            })],
        })
        invoice.action_post()
        self.assertEqual(invoice.vat_taxable_amount, 1000)
        self.assertFalse(invoice.vat_is_high_value)
        mushak_number = invoice.vat_mushak_number
        self.assertTrue(mushak_number)
        self.assertTrue(invoice.vat_qr_payload)
        with self.assertRaises(UserError):
            invoice.write({'invoice_date': date(2026, 1, 16)})
        with self.assertRaises(UserError):
            invoice.invoice_line_ids.write({'price_unit': 900})
        with self.assertRaises(UserError):
            invoice.unlink()
        with self.assertRaises(UserError):
            invoice.button_cancel()
        invoice.write({'vat_cancellation_reason': 'Duplicate invoice issued.'})
        invoice.button_cancel()
        self.assertEqual(invoice.vat_cancellation_state, 'requested')
        manager = self.env.ref('base.user_admin')
        invoice.with_user(manager).action_approve_vat_cancellation()
        self.assertEqual(invoice.state, 'cancel')
        self.assertEqual(invoice.vat_cancellation_state, 'approved')
        self.assertEqual(invoice.vat_mushak_number, mushak_number)

    def test_locked_vat_records_cannot_be_edited_or_deleted(self):
        coefficient = self.env['vat.io.coefficient'].create({
            'product_tmpl_id': self.service.product_tmpl_id.id,
        })
        manager = self.env.ref('base.user_admin')
        coefficient.with_user(manager).action_approve()
        with self.assertRaises(UserError):
            coefficient.write({'value_addition': 10})
        with self.assertRaises(UserError):
            coefficient.unlink()

        opening = self.env['vat.stock.opening'].create({
            'company_id': self.company.id, 'unit_id': self.unit.id,
            'product_id': self.service.id, 'effective_date': date(2026, 1, 1),
            'quantity': 1, 'value': 100, 'source_reference': 'Opening test',
        })
        opening.with_user(manager).action_approve()
        with self.assertRaises(UserError):
            opening.write({'quantity': 2})
        with self.assertRaises(UserError):
            opening.unlink()

        vat_return = self.env['vat.return'].create({
            'company_id': self.company.id, 'period_id': self.period.id,
            'nbr_acknowledgement': 'TEST-ACK-001',
        })
        vat_return.write({'state': 'approved'})
        vat_return.with_user(manager).action_submit()
        with self.assertRaises(UserError):
            vat_return.write({'opening_balance': 50})
        with self.assertRaises(UserError):
            vat_return.unlink()

    def test_vendor_bill_total_duty_matches_hs_tariffs(self):
        expense_account = self.env['account.account'].search([
            ('company_ids', 'in', self.company.id), ('account_type', '=', 'expense'),
        ], limit=1)
        self.assertTrue(expense_account, 'The test company needs an expense account.')
        vendor = self.env['res.partner'].create({
            'name': 'Duty Test Vendor', 'vat_bin': '1234567890123',
        })
        challan_doc = self.env['ir.attachment'].create({
            'name': 'test_challan.pdf', 'raw': b'%PDF-1.4\n', 'mimetype': 'application/pdf',
        })
        hs_code = self.env['zencore.hs.code'].create({
            'hscode': '9403.60.00',
            'tariff_description': 'Test duty item',
            'cd': 0.06, 'rd': 0.08, 'sd': 0.10, 'vat': 0.15, 'ait': 0.05, 'at': 0.02,
        })
        duty_product = self.env['product.product'].create({
            'name': 'Duty Test Chair', 'type': 'consu', 'hs_code_id': hs_code.id,
        })
        po = self.env['purchase.order'].create({
            'partner_id': vendor.id,
            'order_line': [(0, 0, {
                'product_id': duty_product.id,
                'name': duty_product.name,
                'product_qty': 1.0,
                'price_unit': 2000.0,
            })],
        })
        self.assertAlmostEqual(po.total_duty, 920.0, places=2)

        bill = self.env['account.move'].create({
            'move_type': 'in_invoice',
            'partner_id': vendor.id,
            'invoice_date': date(2026, 1, 15),
            'vat_unit_id': self.unit.id,
            'vat_supplier_document_number': 'CH-DUTY-001',
            'vat_supplier_document_date': date(2026, 1, 15),
            'vat_supplier_document_id': challan_doc.id,
            'invoice_line_ids': [(0, 0, {
                'product_id': duty_product.id,
                'name': duty_product.name,
                'quantity': 1.0,
                'price_unit': 2000.0,
                'account_id': expense_account.id,
                'tax_ids': [(5, 0, 0)],
            })],
        })
        self.assertAlmostEqual(bill.total_duty, po.total_duty, places=2)
        self.assertAlmostEqual(bill.amount_total, 2000.0, places=2)
        bill.action_post()
        self.assertAlmostEqual(bill.total_duty, po.total_duty, places=2)
        self.assertAlmostEqual(bill.amount_residual, 2000.0, places=2)

        zero_bill = self.env['account.move'].create({
            'move_type': 'in_invoice',
            'partner_id': vendor.id,
            'invoice_date': date(2026, 1, 15),
            'vat_unit_id': self.unit.id,
            'invoice_line_ids': [(0, 0, {
                'product_id': self.service.id,
                'name': self.service.name,
                'quantity': 1.0,
                'price_unit': 500.0,
                'account_id': expense_account.id,
                'tax_ids': [(5, 0, 0)],
            })],
        })
        self.assertAlmostEqual(zero_bill.total_duty, 0.0, places=2)

        refund = self.env['account.move'].create({
            'move_type': 'in_refund',
            'partner_id': vendor.id,
            'invoice_date': date(2026, 1, 15),
            'vat_unit_id': self.unit.id,
            'invoice_line_ids': [(0, 0, {
                'product_id': duty_product.id,
                'name': duty_product.name,
                'quantity': 1.0,
                'price_unit': 2000.0,
                'account_id': expense_account.id,
                'tax_ids': [(5, 0, 0)],
            })],
        })
        self.assertAlmostEqual(refund.total_duty, 920.0, places=2)

        income_account = self.env['account.account'].search([
            ('company_ids', 'in', self.company.id), ('account_type', '=', 'income'),
        ], limit=1)
        self.assertTrue(income_account, 'The test company needs an income account.')
        customer_inv = self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': vendor.id,
            'invoice_date': date(2026, 1, 15),
            'vat_unit_id': self.unit.id,
            'invoice_line_ids': [(0, 0, {
                'product_id': duty_product.id,
                'name': duty_product.name,
                'quantity': 1.0,
                'price_unit': 2000.0,
                'account_id': income_account.id,
                'tax_ids': [(5, 0, 0)],
            })],
        })
        self.assertAlmostEqual(customer_inv.total_duty, 0.0, places=2)

    def test_vendor_bill_vds_uses_total_duty_and_hides_move_id_views(self):
        expense_account = self.env['account.account'].search([
            ('company_ids', 'in', self.company.id), ('account_type', '=', 'expense'),
        ], limit=1)
        income_account = self.env['account.account'].search([
            ('company_ids', 'in', self.company.id), ('account_type', '=', 'income'),
        ], limit=1)
        self.assertTrue(expense_account and income_account)
        vds_partner = self.env['res.partner'].create({
            'name': 'VDS Total Duty Partner',
            'vat_bin': '3213213213213',
            'vat_vds_applicable_supplier': True,
            'vat_vds_withholding_entity': True,
        })
        challan_doc = self.env['ir.attachment'].create({
            'name': 'vds_duty.pdf', 'raw': b'%PDF-1.4\n', 'mimetype': 'application/pdf',
        })
        hs_code = self.env['zencore.hs.code'].create({
            'hscode': '9403.99.00',
            'tariff_description': 'VDS duty item',
            'cd': 0.06, 'rd': 0.08, 'sd': 0.10, 'vat': 0.15, 'ait': 0.05, 'at': 0.02,
        })
        duty_product = self.env['product.product'].create({
            'name': 'VDS Duty Table', 'type': 'consu', 'hs_code_id': hs_code.id,
        })
        bill = self.env['account.move'].create({
            'move_type': 'in_invoice',
            'partner_id': vds_partner.id,
            'invoice_date': date(2026, 1, 15),
            'vat_unit_id': self.unit.id,
            'vat_vds_rate': 10.0,
            'vat_supplier_document_number': 'CH-VDS-230',
            'vat_supplier_document_date': date(2026, 1, 15),
            'vat_supplier_document_id': challan_doc.id,
            'invoice_line_ids': [(0, 0, {
                'product_id': duty_product.id,
                'name': duty_product.name,
                'quantity': 5.0,
                'price_unit': 100.0,
                'account_id': expense_account.id,
                'tax_ids': [(5, 0, 0)],
            })],
        })
        self.assertAlmostEqual(bill.total_duty, 230.0, places=2)
        self.assertAlmostEqual(bill.vat_vds_amount, 23.0, places=2)
        bill.action_post()
        self.assertEqual(len(bill.vat_vds_certificate_ids), 1)
        self.assertAlmostEqual(bill.vat_vds_certificate_ids.base_amount, 230.0, places=2)
        self.assertAlmostEqual(bill.vat_vds_certificate_ids.amount, 23.0, places=2)

        refund = self.env['account.move'].create({
            'move_type': 'in_refund',
            'partner_id': vds_partner.id,
            'invoice_date': date(2026, 1, 16),
            'vat_unit_id': self.unit.id,
            'reversed_entry_id': bill.id,
            'vat_adjustment_reason': 'VDS return',
            'vat_vds_rate': 10.0,
            'vat_supplier_document_number': 'CN-VDS-230',
            'vat_supplier_document_date': date(2026, 1, 16),
            'vat_supplier_document_id': challan_doc.id,
            'invoice_line_ids': [(0, 0, {
                'product_id': duty_product.id,
                'name': duty_product.name,
                'quantity': 5.0,
                'price_unit': 100.0,
                'account_id': expense_account.id,
                'tax_ids': [(5, 0, 0)],
            })],
        })
        self.assertAlmostEqual(refund.vat_vds_amount, -23.0, places=2)

        with self.assertRaises(ValidationError):
            bill_bad_low = self.env['account.move'].create({
                'move_type': 'in_invoice', 'partner_id': vds_partner.id, 'vat_vds_rate': -1.0,
            })
        with self.assertRaises(ValidationError):
            self.env['account.move'].create({
                'move_type': 'in_invoice', 'partner_id': vds_partner.id, 'vat_vds_rate': 101.0,
            })

        customer_inv = self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': vds_partner.id,
            'invoice_date': date(2026, 1, 15),
            'vat_unit_id': self.unit.id,
            'vat_vds_rate': 10.0,
            'invoice_line_ids': [(0, 0, {
                'product_id': duty_product.id,
                'name': duty_product.name,
                'quantity': 1.0,
                'price_unit': 1000.0,
                'account_id': income_account.id,
                'tax_ids': [(5, 0, 0)],
            })],
        })
        self.assertAlmostEqual(customer_inv.vat_vds_amount, 100.0, places=2)

        manual_cert = self.env['vat.vds.certificate'].create({
            'company_id': self.company.id,
            'unit_id': self.unit.id,
            'partner_id': vds_partner.id,
            'direction': 'deducted',
            'base_amount': 230.0,
            'rate': 10.0,
        })
        self.assertFalse(manual_cert.move_id)
        self.assertAlmostEqual(manual_cert.amount, 23.0, places=2)

    def test_direct_binary_upload_and_non_asset_attachment_guard(self):
        expense_account = self.env['account.account'].search([
            ('company_ids', 'in', self.company.id), ('account_type', '=', 'expense'),
        ], limit=1)
        self.assertTrue(expense_account)
        vendor = self.env['res.partner'].create({
            'name': 'Direct Upload Vendor',
            'vat_bin': '9876543210987',
            'vat_registration_status': 'registered',
        })
        hs_code = self.env['zencore.hs.code'].create({
            'hscode': '9403.70.00',
            'tariff_description': 'Upload test item',
            'vat': 0.15,
        })
        product = self.env['product.product'].create({
            'name': 'Upload Test Goods', 'type': 'consu', 'hs_code_id': hs_code.id,
        })
        sample_pdf = b64encode(b'%PDF-1.4\n%Test\n')

        # 1. System/web asset attachments must be rejected on legacy Many2one fields.
        asset_att = self.env['ir.attachment'].create({
            'name': 'web.assets_web.min.js',
            'url': '/web/assets/test/web.assets_web.min.js',
            'res_model': 'ir.ui.view',
            'public': True,
            'raw': b'console.log(1);',
            'mimetype': 'application/javascript',
        })
        with self.assertRaises(ValidationError):
            self.env['account.move'].create({
                'move_type': 'in_invoice',
                'partner_id': vendor.id,
                'invoice_date': date(2026, 1, 15),
                'vat_unit_id': self.unit.id,
                'vat_supplier_document_id': asset_att.id,
            })

        # 2. Deleting a non-asset attachment linked via legacy field must not fail FK restrict.
        temp_att = self.env['ir.attachment'].create({
            'name': 'temp_challan.pdf', 'raw': b'%PDF-1.4\n', 'mimetype': 'application/pdf',
        })
        bill_legacy = self.env['account.move'].create({
            'move_type': 'in_invoice',
            'partner_id': vendor.id,
            'invoice_date': date(2026, 1, 15),
            'vat_unit_id': self.unit.id,
            'vat_supplier_document_id': temp_att.id,
        })
        temp_att.unlink()
        self.assertFalse(bill_legacy.vat_supplier_document_id)

        # 3. Direct Binary upload on Vendor Bill satisfies compliance check and posts cleanly.
        bill_direct = self.env['account.move'].create({
            'move_type': 'in_invoice',
            'partner_id': vendor.id,
            'invoice_date': date(2026, 1, 15),
            'vat_unit_id': self.unit.id,
            'vat_supplier_document_number': 'CH-BIN-001',
            'vat_supplier_document_date': date(2026, 1, 15),
            'vat_supplier_document_file': sample_pdf,
            'vat_supplier_document_filename': 'challan_bin.pdf',
            'invoice_line_ids': [(0, 0, {
                'product_id': product.id,
                'name': product.name,
                'quantity': 1.0,
                'price_unit': 1000.0,
                'account_id': expense_account.id,
                'tax_ids': [(5, 0, 0)],
            })],
        })
        bill_direct.action_post()
        self.assertEqual(bill_direct.state, 'posted')
        self.assertTrue(bill_direct.vat_supplier_document_file)

        # 4. Registration document and certificate enforce direct upload or legacy attachment.
        manager_group = self.env.ref('zsl_vat.group_vat_manager')
        self.env.user.write({'group_ids': [(4, manager_group.id)]})
        with self.assertRaises(ValidationError):
            self.env['vat.registration.certificate'].create({
                'company_id': self.company.id,
                'taxpayer_name': 'Test Co',
                'bin': '1234567890123',
                'registration_type': 'vat',
                'issue_date': date(2026, 1, 1),
                'effective_date': date(2026, 1, 1),
                'issuing_authority': 'NBR',
                'certificate_reference': 'CERT-001',
                'registered_address': 'Dhaka',
            })
        cert = self.env['vat.registration.certificate'].create({
            'company_id': self.company.id,
            'taxpayer_name': 'Test Co',
            'bin': '1234567890123',
            'registration_type': 'vat',
            'issue_date': date(2026, 1, 1),
            'effective_date': date(2026, 1, 1),
            'issuing_authority': 'NBR',
            'certificate_reference': 'CERT-002',
            'registered_address': 'Dhaka',
            'original_pdf_file': sample_pdf,
            'original_pdf_filename': 'nbr_cert.pdf',
        })
        self.assertTrue(cert.original_pdf_file)
