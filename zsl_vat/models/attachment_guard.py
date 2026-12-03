from odoo import _
from odoo.exceptions import ValidationError

NON_ASSET_ATTACHMENT_DOMAIN = "[('url', 'not like', '/web/assets/%'), ('res_model', '!=', 'ir.ui.view')]"


def is_system_asset_attachment(attachment):
    """Return True when an ir.attachment record represents an Odoo web asset bundle."""
    if not attachment:
        return False
    url = attachment.url or ''
    name = attachment.name or ''
    return (
        url.startswith('/web/assets/')
        or name.startswith('web.assets_')
        or attachment.res_model == 'ir.ui.view'
    )


def ensure_non_asset_attachments(records, field_names):
    """Reject linking Odoo system/web asset attachments to VAT compliance records."""
    for record in records:
        for field_name in field_names:
            attachment = record[field_name]
            if attachment and is_system_asset_attachment(attachment):
                field_label = record._fields[field_name].string or field_name
                raise ValidationError(
                    _('%s cannot reference an Odoo system or web asset attachment (%s). Upload the document directly instead.')
                    % (field_label, attachment.display_name)
                )

