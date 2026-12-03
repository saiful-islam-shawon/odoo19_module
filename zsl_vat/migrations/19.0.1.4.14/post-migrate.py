from odoo import SUPERUSER_ID, api

from odoo.addons.zsl_vat.models.attachment_guard import is_system_asset_attachment

ATTACHMENT_FIELD_MAPPINGS = (
    ('account.move', 'vat_supplier_document_id', 'vat_supplier_document_file', 'vat_supplier_document_filename'),
    ('vat.import.declaration', 'customs_evidence_id', 'customs_evidence_file', 'customs_evidence_filename'),
    ('vat.import.creditable.tax', 'evidence_id', 'evidence_file', 'evidence_filename'),
    ('vat.registration.authorised.person', 'authorisation_attachment_id', 'authorisation_file', 'authorisation_filename'),
    ('vat.registration.document', 'attachment_id', 'attachment_file', 'attachment_filename'),
    ('vat.registration.certificate', 'original_pdf_id', 'original_pdf_file', 'original_pdf_filename'),
    ('stock.picking', 'vat_delivery_evidence_id', 'vat_delivery_evidence_file', 'vat_delivery_evidence_filename'),
)


def migrate(cr, version):
    """Copy valid legacy ir.attachment files to direct Binary fields and purge any asset links."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    for model_name, legacy_field, file_field, filename_field in ATTACHMENT_FIELD_MAPPINGS:
        Model = env[model_name].with_context(active_test=False)
        records = Model.search([(legacy_field, '!=', False)])
        for record in records:
            attachment = record[legacy_field]
            if is_system_asset_attachment(attachment):
                record.write({legacy_field: False})
                continue
            if not record[file_field] and attachment.datas:
                record.write({
                    file_field: attachment.datas,
                    filename_field: attachment.name or 'document',
                })

