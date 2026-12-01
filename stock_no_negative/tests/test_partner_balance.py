from lxml import etree

from odoo import fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests import Form, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestPartnerBalance(AccountTestInvoicingCommon):
    """Tests for Partner Balance display across Sales, Purchase, and Accounting."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create({"name": "Shawon Partner"})
        cls.child_contact = cls.env["res.partner"].create(
            {"name": "Shawon Child", "parent_id": cls.partner.id}
        )
        cls.receivable_account = cls.company_data["default_account_receivable"]
        cls.payable_account = cls.company_data["default_account_payable"]
        cls.revenue_account = cls.company_data["default_account_revenue"]
        cls.expense_account = cls.company_data["default_account_expense"]

        # Create a posted customer invoice for $1,480.00
        cls.invoice = cls.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": cls.partner.id,
                "invoice_date": fields.Date.today(),
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "name": "Test Sales Line",
                            "account_id": cls.revenue_account.id,
                            "price_unit": 1480.0,
                            "quantity": 1.0,
                        },
                    )
                ],
            }
        )
        cls.invoice.action_post()

        # Create a posted vendor bill for $330.00 -> net balance = 1480 - 330 = 1150.0
        cls.bill = cls.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "partner_id": cls.partner.id,
                "invoice_date": fields.Date.today(),
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "name": "Test Purchase Line",
                            "account_id": cls.expense_account.id,
                            "price_unit": 330.0,
                            "quantity": 1.0,
                        },
                    )
                ],
            }
        )
        cls.bill.action_post()

        # Draft invoice must NOT affect total posted balance
        cls.draft_invoice = cls.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": cls.partner.id,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "name": "Draft Line",
                            "account_id": cls.revenue_account.id,
                            "price_unit": 500.0,
                            "quantity": 1.0,
                        },
                    )
                ],
            }
        )

    def test_01_partner_balance_on_all_six_forms(self):
        """Verify partner_balance computes 1150.0 across all 6 target forms."""
        multi_user = new_test_user(
            self.env,
            login="multi_role_partner_balance_test",
            groups="sales_team.group_sale_salesman,purchase.group_purchase_user,account.group_account_user",
        )
        env = self.env(user=multi_user)

        # 1. Sales Order / Quotation (unsaved Form onchange)
        with Form(env["sale.order"]) as so_form:
            self.assertEqual(so_form.partner_balance, 0.0)
            so_form.partner_id = self.partner
            self.assertAlmostEqual(so_form.partner_balance, 1150.0)
            so_form.partner_id = self.child_contact
            self.assertAlmostEqual(so_form.partner_balance, 1150.0)

        # 2. RFQ / Purchase Order (unsaved Form onchange)
        with Form(env["purchase.order"]) as po_form:
            self.assertEqual(po_form.partner_balance, 0.0)
            po_form.partner_id = self.partner
            self.assertAlmostEqual(po_form.partner_balance, 1150.0)

        # 3. Customer Invoice
        with Form(
            env["account.move"].with_context(default_move_type="out_invoice")
        ) as inv_form:
            self.assertEqual(inv_form.partner_balance, 0.0)
            inv_form.partner_id = self.partner
            self.assertAlmostEqual(inv_form.partner_balance, 1150.0)

        # 4. Customer Payment (Receive)
        with Form(
            env["account.payment"].with_context(
                default_payment_type="inbound",
                default_partner_type="customer",
            )
        ) as cust_pay_form:
            self.assertEqual(cust_pay_form.partner_balance, 0.0)
            cust_pay_form.partner_id = self.partner
            self.assertAlmostEqual(cust_pay_form.partner_balance, 1150.0)

        # 5. Vendor Bill
        with Form(
            env["account.move"].with_context(default_move_type="in_invoice")
        ) as bill_form:
            self.assertEqual(bill_form.partner_balance, 0.0)
            bill_form.partner_id = self.partner
            self.assertAlmostEqual(bill_form.partner_balance, 1150.0)

        # 6. Vendor Payment (Send)
        with Form(
            env["account.payment"].with_context(
                default_payment_type="outbound",
                default_partner_type="supplier",
            )
        ) as vend_pay_form:
            self.assertEqual(vend_pay_form.partner_balance, 0.0)
            vend_pay_form.partner_id = self.partner
            self.assertAlmostEqual(vend_pay_form.partner_balance, 1150.0)

    def test_02_negative_balance_when_payable_exceeds_receivable(self):
        """Verify negative partner balance when credits exceed debits."""
        vendor_only = self.env["res.partner"].create({"name": "Vendor Only"})
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "partner_id": vendor_only.id,
                "invoice_date": fields.Date.today(),
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "name": "Vendor Expense",
                            "account_id": self.expense_account.id,
                            "price_unit": 400.0,
                            "quantity": 1.0,
                        },
                    )
                ],
            }
        )
        bill.action_post()
        po = self.env["purchase.order"].create({"partner_id": vendor_only.id})
        self.assertAlmostEqual(po.partner_balance, -400.0)

    def test_03_non_accounting_users_see_true_balance(self):
        """Sales and Purchase users without full accounting rights see true balance."""
        sales_user = new_test_user(
            self.env,
            login="sales_partner_balance_test",
            groups="sales_team.group_sale_salesman",
        )
        purchase_user = new_test_user(
            self.env,
            login="purchase_partner_balance_test",
            groups="purchase.group_purchase_user",
        )
        so = self.env["sale.order"].with_user(sales_user).create(
            {"partner_id": self.partner.id}
        )
        po = self.env["purchase.order"].with_user(purchase_user).create(
            {"partner_id": self.partner.id}
        )
        self.assertAlmostEqual(so.partner_balance, 1150.0)
        self.assertAlmostEqual(po.partner_balance, 1150.0)

    def test_04_view_arch_placements_and_invisibility(self):
        """Verify XML view inheritance injects partner_balance in expected places."""
        so_arch = etree.fromstring(self.env["sale.order"].get_view()["arch"])
        self.assertTrue(so_arch.xpath("//field[@name='payment_term_id']/following-sibling::field[@name='partner_balance']"))

        po_arch = etree.fromstring(self.env["purchase.order"].get_view()["arch"])
        self.assertTrue(po_arch.xpath("//field[@name='partner_ref']/following-sibling::field[@name='partner_balance']"))

        move_arch = etree.fromstring(self.env["account.move"].get_view()["arch"])
        pb_move_fields = move_arch.xpath("//group[@id='header_left_group']//field[@name='partner_balance']")
        self.assertEqual(len(pb_move_fields), 2)
        invisibles = {el.get("invisible") for el in pb_move_fields}
        self.assertEqual(
            invisibles,
            {"not partner_id or move_type != 'out_invoice'", "not partner_id or move_type != 'in_invoice'"},
        )

        pay_arch = etree.fromstring(self.env["account.payment"].get_view()["arch"])
        self.assertTrue(pay_arch.xpath("//group[@name='group2']/field[@name='partner_balance']"))
