from odoo import fields, models, api, _
from odoo.exceptions import UserError, ValidationError
import logging
import re

_logger = logging.getLogger(__name__)


class ZcBookmarkHistory(models.Model):
    _name = 'zc.bookmark.history'
    _description = 'Store all track history'
    _rec_name = 'recipient_name_id'
    _inherit  = ['mail.thread', 'mail.activity.mixin']

    date = fields.Date(string="Date", tracking=True)
    recipient_name_id = fields.Many2one('res.partner', string="Recipient Name", tracking=True, store=True)
    state_id = fields.Many2one(
        'res.country.state',
        related="recipient_name_id.state_id",
        store=True,
        string="Division",
        index=True
    )
    book_line_ids = fields.One2many(
        'book.list',
        'history_id',
        string="Books",
        store=True
    )
    district_id = fields.Many2one(
        'res.district',
        related="recipient_name_id.district_id",
        store=True,
        string="District",
        index=True
    )
    thana_id = fields.Many2one(
        'res.thana',
        related="recipient_name_id.thana_id",
        store=True,
        string="Thana",
        index=True
    )
    sales_person = fields.Many2one('res.users', string="Sales Person", tracking=True, default=lambda self: self.env.user)
    remark = fields.Text(string="Remarks", tracking=True)
    status = fields.Selection([
        ('draft',     'Draft'),
        ('confirmed', 'Confirmed'),
        ('validated', 'Validated'),
        ('cancelled', 'Cancelled'),
    ], string="Status", default='draft', tracking=True)
    total_amount = fields.Float(string="Total Amount", compute="_compute_amount", store=True)
    total_qty = fields.Float(string="Total Quantity", compute="_total_quantity", store=True)
    product_ids = fields.Char(string="Products", compute="_total_product", store=True)

    is_promotional = fields.Boolean(
        string="Is it promotional book?",
        default=False,
        tracking=True,
        help="When enabled and the record is validated, "
             "the Amarsoft SMS wizard will open. "
             "Status changes to Validated only after SMS is sent or skipped.",
    )

    sms_count = fields.Integer(
        string='SMS Count',
        compute='_compute_sms_count',
        store=False,
        help='Number of SMS messages sent from this bookmark record.',
    )

    def _compute_sms_count(self):
        sms_history = self.env['amarsoft.sms.history'].sudo()
        for rec in self:
            # Skip DB search on unsaved records (NewId) and resolve integer ID on onchange
            origin_id = rec._origin.id
            if not origin_id or not isinstance(origin_id, int):
                rec.sms_count = 0
                continue
            rec.sms_count = sms_history.search_count([
                ('bookmark_history_id', '=', origin_id)
            ])

    def action_view_sms_history(self):
        """Open SMS history filtered to this bookmark."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('SMS History'),
            'res_model': 'amarsoft.sms.history',
            'view_mode': 'list,form',
            'domain': [('bookmark_history_id', '=', self.id)],
            'context': {'default_bookmark_history_id': self.id},
        }

    def action_send_sms_manual(self):
        """Manually open SMS wizard from smart button (any state)."""
        self.ensure_one()
        return self._open_amarsoft_sms_wizard()


    @api.depends('book_line_ids.product_id')
    def _total_product(self):
        for rec in self:
            rec.product_ids = ', '.join(rec.book_line_ids.mapped('product_id.name'))

    @api.depends('book_line_ids.qty')
    def _total_quantity(self):
        for rec in self:
            rec.total_qty = sum(rec.book_line_ids.mapped('qty'))

    @api.depends('book_line_ids.amount')
    def _compute_amount(self):
        for rec in self:
            rec.total_amount = sum(rec.book_line_ids.mapped('amount'))

    def action_draft(self):
        self.status = 'draft'

    def action_confirm(self):
        self.status = 'confirmed'

    def action_validated(self):
        """
        - Non-promotional: set status to 'validated' immediately.
        - Promotional: open the Amarsoft SMS wizard WITHOUT changing status.
          Status is set to 'validated' only after SMS is sent or skipped
          inside the wizard.  Cancelling the wizard leaves status as 'confirmed'.
        """
        self.ensure_one()

        if not self.is_promotional:
            self.status = 'validated'
            return

        # Promotional path — open wizard; status stays 'confirmed' until wizard completes
        return self._open_amarsoft_sms_wizard()

    def action_mark_validated(self):
        """Called by the SMS wizard to finalize the status after send/skip."""
        for rec in self:
            rec.status = 'validated'

    def action_cancel(self):
        self.status = 'cancelled'

    def action_reset(self):
        self.status = 'draft'

    @staticmethod
    def _normalise_bd_mobile(phone):
        if not phone:
            return False
        phone = str(phone).strip()
        phone = re.sub(r'[\s\-\(\)\+]', '', phone)
        if phone.startswith('+'):
            phone = phone[1:]
        if phone.startswith('0') and len(phone) == 11:
            phone = '880' + phone[1:]
        elif not phone.startswith('880') and len(phone) == 10:
            phone = '880' + phone
        return phone or False

    def _open_amarsoft_sms_wizard(self):
        """Open one SMS wizard for all records in self (single or bulk)."""
        # Collect all partner numbers across all records
        seen_numbers = set()
        all_numbers = []
        partner_names = []
        for rec in self:
            partner = rec.recipient_name_id
            if partner:
                partner_names.append(partner.name)
                raw = (
                    getattr(partner, 'mobile', '') or
                    getattr(partner, 'phone', '') or ''
                )
                num = rec._normalise_bd_mobile(raw) if raw else ''
                if num and num not in seen_numbers:
                    seen_numbers.add(num)
                    all_numbers.append(num)

        mobile_display = ','.join(all_numbers)
        names_display = ', '.join(partner_names)

        # Comma-separated IDs for all bookmark records
        bookmark_ids_str = ','.join(str(r.id) for r in self)
        # Primary record for single-record fallback
        primary = self[0]

        # Auto-load default template for zc.bookmark.history model
        default_message = ''
        default_template_id = False
        try:
            bk_template = self.env['amarsoft.sms.template'].sudo().search([
                ('model', '=', 'zc.bookmark.history'),
                ('active', '=', True),
            ], limit=1)
            if bk_template:
                default_template_id = bk_template.id
                try:
                    # Render against primary record for preview
                    default_message = bk_template.render(primary)
                except Exception:
                    default_message = bk_template.body or ''
            else:
                try:
                    cfg = self.env['amarsoft.config'].sudo().get_active_config()
                    if hasattr(cfg, 'default_template_id') and cfg.default_template_id:
                        default_template_id = cfg.default_template_id.id
                        default_message = cfg.default_template_id.body or ''
                except Exception:
                    pass
        except Exception:
            pass

        wizard = self.env['amarsoft.sms.wizard'].create({
            'picking_ids_str': '',
            'picking_id': False,
            'mobile': mobile_display,
            'partner_name': names_display,
            'bookmark_history_id': primary.id,
            'bookmark_ids_str': bookmark_ids_str,
            'template_id': default_template_id,
            'message': default_message,
        })

        if len(self) == 1:
            title = _('Send SMS — %s') % (primary.recipient_name_id.name or primary.display_name)
        else:
            title = _('Send SMS — %d Bookmark Records') % len(self)

        return {
            'type': 'ir.actions.act_window',
            'name': title,
            'res_model': 'amarsoft.sms.wizard',
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'new',
            'context': dict(self.env.context),
        }

    def action_bulk_validated(self):
        """
        Called from the bulk server action (list view Actions menu).
        - Non-promotional records are validated immediately.
        - Promotional records are grouped and ONE SMS wizard is opened for all.
        """
        # Split into promotional and non-promotional
        non_promo = self.filtered(lambda r: not r.is_promotional and r.status == 'confirmed')
        promo = self.filtered(lambda r: r.is_promotional and r.status == 'confirmed')

        # Validate non-promotional records immediately
        if non_promo:
            non_promo.write({'status': 'validated'})

        # Open ONE wizard for all promotional records
        if promo:
            return promo._open_amarsoft_sms_wizard()

        return {'type': 'ir.actions.act_window_close'}


class BookList(models.Model):
    _name = 'book.list'
    _description = 'Book List'

    product_id = fields.Many2one(
        'product.template',
        string="Book",
        required=True,
        store=True
    )

    history_id = fields.Many2one(
        'zc.bookmark.history',
        string="History",
        store=True
    )

    amount = fields.Float(string="Amount")
    qty = fields.Integer(string="Quantity")
    per_unit_id = fields.Many2one(
        'uom.uom', related="product_id.uom_id", store=True, string="Unit", index=True
    )


class AmarsoftSmsHistory(models.Model):
    """Extend amarsoft.sms.history to link SMS history records to bookmark history."""
    _inherit = 'amarsoft.sms.history'

    bookmark_history_id = fields.Many2one(
        'zc.bookmark.history',
        string='Bookmark History',
        ondelete='set null',
        index=True,
    )


class AmarsoftSmsWizard(models.TransientModel):
    """Extend amarsoft.sms.wizard to support bookmark history fields and validation."""
    _inherit = 'amarsoft.sms.wizard'

    bookmark_history_id = fields.Many2one(
        'zc.bookmark.history',
        string='Primary Bookmark',
        readonly=True,
        ondelete='set null',
    )
    bookmark_ids_str = fields.Char(
        string='All Bookmark IDs',
    )

    def _get_all_bookmarks(self):
        """Return all bookmark history records targeted by this wizard."""
        if self.bookmark_ids_str:
            ids = [int(i) for i in self.bookmark_ids_str.split(',') if i.strip().isdigit()]
            return self.env['zc.bookmark.history'].browse(ids).exists()
        if self.bookmark_history_id:
            return self.bookmark_history_id.exists()
        return self.env['zc.bookmark.history']

    def _get_bookmark_partner_mobiles(self, bookmark):
        """Return deduplicated normalized mobile/phone numbers for a bookmark recipient."""
        partner = bookmark.recipient_name_id
        if not partner:
            return []
        seen = set()
        numbers = []
        for field_name in ('mobile', 'phone'):
            raw = getattr(partner, field_name, False) or ''
            if not raw:
                continue
            num = bookmark._normalise_bd_mobile(raw)
            if num and num not in seen:
                seen.add(num)
                numbers.append(num)
        return numbers

    def _resolve_bookmark_message(self, bookmark, total_count):
        """Resolve SMS text for a bookmark record without losing manual single-record edits."""
        if total_count == 1 and self.message:
            return self.message
        if self.template_id:
            try:
                return self.template_id.render(bookmark)
            except Exception:
                return self.message or ''
        return self.message or ''

    def _finalize_bookmarks(self, bookmarks):
        """Transition confirmed bookmark records to validated status."""
        confirmed = bookmarks.filtered(lambda b: b.status == 'confirmed')
        if confirmed:
            confirmed.action_mark_validated()

    def action_send_and_validate(self):
        """Send SMS for bookmark records when opened from zc.bookmark.history, else delegate to super."""
        self.ensure_one()
        if self._get_all_pickings():
            return super().action_send_and_validate()

        all_bookmarks = self._get_all_bookmarks()
        if not all_bookmarks:
            return super().action_send_and_validate()

        if not self.message and not self.template_id:
            raise UserError(_('Please enter a message or select a template.'))

        config = self.env['amarsoft.config'].sudo().get_active_config()
        failed_responses = []
        total_count = len(all_bookmarks)

        for rec in all_bookmarks:
            partner_mobiles = self._get_bookmark_partner_mobiles(rec)
            if not partner_mobiles:
                _logger.warning(
                    "zencore_bookmark_history: no mobile/phone for %s — skipping SMS",
                    rec.display_name,
                )
                continue

            msg = self._resolve_bookmark_message(rec, total_count)
            if not msg:
                continue

            bulk = ','.join(partner_mobiles)
            response = config.send_sms(bulk, msg)

            for number in partner_mobiles:
                history_rec = self.env['amarsoft.sms.history'].log(
                    mobile=number,
                    message=msg,
                    response=response,
                    sender_id_used=config.sender_id,
                    template_id=self.template_id.id if self.template_id else None,
                    partner_id=rec.recipient_name_id.id if rec.recipient_name_id else None,
                )
                history_rec.sudo().write({'bookmark_history_id': rec.id})

            if hasattr(rec, 'message_post'):
                self._post_chatter(rec, partner_mobiles, response, msg)

            if not response.get('success'):
                failed_responses.append((rec.display_name, response))

        if failed_responses:
            details = '\n'.join(
                f'{name}: code={r.get("response_code", "?")} {r.get("meaning", "")}'
                for name, r in failed_responses
            )
            raise UserError(_(
                'SMS failed for the following bookmark records:\n%s\n\n'
                'Use "Skip and Validate" to proceed without SMS.'
            ) % details)

        if self.template_id:
            self.template_id.sudo().write({
                'usage_count': self.template_id.usage_count + total_count,
                'last_used': fields.Datetime.now(),
            })

        self._finalize_bookmarks(all_bookmarks)
        return {'type': 'ir.actions.act_window_close'}

    def action_skip_and_validate(self):
        """Validate bookmark records without sending SMS when opened from zc.bookmark.history."""
        self.ensure_one()
        if self._get_all_pickings():
            return super().action_skip_and_validate()

        all_bookmarks = self._get_all_bookmarks()
        if not all_bookmarks:
            return super().action_skip_and_validate()

        self._finalize_bookmarks(all_bookmarks)
        return {'type': 'ir.actions.act_window_close'}
