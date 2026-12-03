from psycopg2 import sql

LEGACY_ATTACHMENT_COLUMNS = (
    ('account_move', 'vat_supplier_document_id'),
    ('vat_import_declaration', 'customs_evidence_id'),
    ('vat_import_creditable_tax', 'evidence_id'),
    ('vat_registration_authorised_person', 'authorisation_attachment_id'),
    ('vat_registration_document', 'attachment_id'),
    ('vat_registration_certificate', 'original_pdf_id'),
    ('stock_picking', 'vat_delivery_evidence_id'),
)


def migrate(cr, version):
    """Unlink Odoo system/asset attachments from zsl_vat tables before schema update."""
    for table, column in LEGACY_ATTACHMENT_COLUMNS:
        cr.execute(
            """
            SELECT is_nullable
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = %s
              AND column_name = %s
            """,
            (table, column),
        )
        row = cr.fetchone()
        if not row:
            continue
        if row[0] == 'NO':
            cr.execute(
                sql.SQL('ALTER TABLE {table} ALTER COLUMN {column} DROP NOT NULL').format(
                    table=sql.Identifier(table),
                    column=sql.Identifier(column),
                )
            )
        cr.execute(
            sql.SQL(
                """
                UPDATE {table} AS rec
                SET {column} = NULL
                FROM ir_attachment AS att
                WHERE rec.{column} = att.id
                  AND (
                      att.url LIKE '/web/assets/%%'
                      OR att.name LIKE 'web.assets_%%'
                      OR att.res_model = 'ir.ui.view'
                  )
                """
            ).format(
                table=sql.Identifier(table),
                column=sql.Identifier(column),
            )
        )

