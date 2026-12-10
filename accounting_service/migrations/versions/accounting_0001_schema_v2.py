"""Вся схема v2 сервиса учёта (design 3.2)."""
from alembic import op
import sqlalchemy as sa


revision = 'accounting_0001'
down_revision = None
branch_labels = None
depends_on = None


# Рантайм-роль: SELECT/INSERT на всё выдаёт provision.sql (default privileges).
# Здесь — точные права сверх того. Операции, аллокации, журнал и ключи
# идемпотентности append-only и UPDATE не получают. DELETE — только проводкам:
# в открытом периоде они пересобираются (design, развилка 6); закрытый период
# защищает триггер ниже.
RUNTIME_ROLE = "accounting_app"
MUTABLE_TABLES = (
    "warehouses", "material_categories", "materials", "suppliers", "receipt_docs", "batches",
    "purchases", "purchase_lines", "inventories", "inventory_lines", "posting_rules",
    "ledger_entries", "periods", "export_batches",
)

# Проводку закрытого месяца нельзя ни вставить, ни изменить, ни удалить — даже
# при ошибке в коде сервиса. Месяц закрыт = строка periods с closed_at.
CLOSED_PERIOD_GUARD = """
CREATE FUNCTION ledger_closed_period_guard() RETURNS trigger AS $$
DECLARE
    day date;
BEGIN
    FOREACH day IN ARRAY CASE TG_OP
        WHEN 'INSERT' THEN ARRAY[NEW.op_date]
        WHEN 'DELETE' THEN ARRAY[OLD.op_date]
        ELSE ARRAY[OLD.op_date, NEW.op_date] END
    LOOP
        IF EXISTS (SELECT 1 FROM periods
                   WHERE month = date_trunc('month', day)::date AND closed_at IS NOT NULL) THEN
            RAISE EXCEPTION 'period_closed: %', to_char(day, 'YYYY-MM') USING ERRCODE = 'check_violation';
        END IF;
    END LOOP;
    RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER ledger_entries_closed_period
    BEFORE INSERT OR UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION ledger_closed_period_guard();
"""


def _postgres_extras():
    """Триггер и права рантайм-роли. На sqlite (тесты сервиса) — no-op.

    Роль обязана существовать: без неё миграция записалась бы применённой, а
    права UPDATE не выдались бы никогда — сервис упал бы на первой записи.
    Порядок выкатки: provision.sql → accounting-migrate.
    """
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute(CLOSED_PERIOD_GUARD)
    if not bind.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": RUNTIME_ROLE}).scalar():
        raise RuntimeError(f"role {RUNTIME_ROLE} is missing: run accounting_service/provision.sql first")
    for table in MUTABLE_TABLES:
        op.execute(f"GRANT UPDATE ON {table} TO {RUNTIME_ROLE}")
    op.execute(f"GRANT DELETE ON ledger_entries TO {RUNTIME_ROLE}")
    # Default privileges provision.sql дали бы роли INSERT и в alembic_version.
    op.execute(f"REVOKE ALL ON alembic_version FROM {RUNTIME_ROLE}")


def upgrade():
    op.create_table('audit_log',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('action', sa.String(length=50), nullable=False),
    sa.Column('actor_id', sa.String(length=64), nullable=False),
    sa.Column('actor_name', sa.String(length=200), nullable=False),
    sa.Column('payload', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_audit_log_action'), 'audit_log', ['action'], unique=False)
    op.create_table('export_batches',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('month', sa.Date(), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('created_by', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('month', 'version', name='uq_export_batches_month_version')
    )
    op.create_table('issue_postings',
    sa.Column('posting_id', sa.Uuid(), nullable=False),
    sa.Column('content_hash', sa.String(length=64), nullable=False),
    sa.Column('result', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
    sa.PrimaryKeyConstraint('posting_id')
    )
    op.create_table('material_categories',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('account_code', sa.String(length=10), server_default='1010', nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name')
    )
    op.create_table('periods',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('month', sa.Date(), nullable=False),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('closed_by', sa.String(length=64), nullable=True),
    sa.Column('reopen_log', sa.JSON(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('month')
    )
    op.create_table('posting_rules',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('op_type', sa.String(length=30), nullable=False),
    sa.Column('purpose', sa.String(length=30), server_default='', nullable=False),
    sa.Column('debit', sa.String(length=10), nullable=False),
    sa.Column('credit', sa.String(length=10), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('op_type', 'purpose', name='uq_posting_rules_op_purpose')
    )
    op.create_table('suppliers',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=300), nullable=False),
    sa.Column('inn', sa.String(length=20), nullable=True),
    sa.Column('contacts', sa.Text(), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('warehouses',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('inventory_lock_id', sa.Integer(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name')
    )
    op.create_table('inventories',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('warehouse_id', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('started_by', sa.String(length=64), nullable=False),
    sa.Column('started_by_name', sa.String(length=200), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
    sa.Column('closed_by', sa.String(length=64), nullable=True),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('abort_reason', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['warehouse_id'], ['warehouses.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_inventories_warehouse_id'), 'inventories', ['warehouse_id'], unique=False)
    op.create_table('materials',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=300), nullable=False),
    sa.Column('name_uz', sa.String(length=300), nullable=True),
    sa.Column('sku', sa.String(length=100), nullable=True),
    sa.Column('category_id', sa.Integer(), nullable=False),
    sa.Column('unit', sa.String(length=30), nullable=False),
    sa.Column('purchase_unit', sa.String(length=30), nullable=False),
    sa.Column('purchase_factor', sa.Numeric(precision=12, scale=3), server_default='1', nullable=False),
    sa.Column('is_integer', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('min_stock', sa.Numeric(precision=12, scale=3), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.CheckConstraint('purchase_factor > 0', name='ck_materials_factor_positive'),
    sa.ForeignKeyConstraint(['category_id'], ['material_categories.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name')
    )
    op.create_index(op.f('ix_materials_category_id'), 'materials', ['category_id'], unique=False)
    op.create_table('purchases',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('supplier_id', sa.Integer(), nullable=True),
    sa.Column('total_amount', sa.Numeric(precision=14, scale=2), server_default='0', nullable=False),
    sa.Column('comment', sa.Text(), nullable=True),
    sa.Column('actor_id', sa.String(length=64), nullable=False),
    sa.Column('actor_name', sa.String(length=200), nullable=False),
    sa.Column('approved_by', sa.String(length=64), nullable=True),
    sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
    sa.ForeignKeyConstraint(['supplier_id'], ['suppliers.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('inventory_lines',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('inventory_id', sa.Integer(), nullable=False),
    sa.Column('material_id', sa.Integer(), nullable=False),
    sa.Column('qty_book', sa.Numeric(precision=12, scale=3), nullable=False),
    sa.Column('qty_in_requests', sa.Numeric(precision=12, scale=3), nullable=True),
    sa.Column('qty_fact', sa.Numeric(precision=12, scale=3), nullable=True),
    sa.Column('surplus_decision', sa.String(length=10), nullable=True),
    sa.Column('surplus_price', sa.Numeric(precision=14, scale=4), nullable=True),
    sa.ForeignKeyConstraint(['inventory_id'], ['inventories.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['material_id'], ['materials.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('inventory_id', 'material_id', name='uq_inventory_lines_material')
    )
    op.create_table('issues',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('doc_type', sa.String(length=20), nullable=False),
    sa.Column('op_date', sa.Date(), nullable=False),
    sa.Column('warehouse_id', sa.Integer(), nullable=False),
    sa.Column('material_id', sa.Integer(), nullable=False),
    sa.Column('qty', sa.Numeric(precision=12, scale=3), nullable=False),
    sa.Column('total_cost', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('posting_id', sa.Uuid(), nullable=True),
    sa.Column('source_line_id', sa.Uuid(), nullable=True),
    sa.Column('request_number', sa.String(length=20), nullable=True),
    sa.Column('yard_name', sa.String(length=200), nullable=True),
    sa.Column('building_name', sa.String(length=200), nullable=True),
    sa.Column('apartment', sa.String(length=50), nullable=True),
    sa.Column('executor_id', sa.String(length=64), nullable=True),
    sa.Column('executor_name', sa.String(length=200), nullable=True),
    sa.Column('object_kind', sa.String(length=20), nullable=True),
    sa.Column('reason', sa.Text(), nullable=True),
    sa.Column('cost_bearer', sa.String(length=30), server_default='uk', nullable=False),
    sa.Column('no_photo_reason', sa.Text(), nullable=True),
    sa.Column('photo_media_ids', sa.JSON(), nullable=False),
    sa.Column('reversal_of_issue_id', sa.Integer(), nullable=True),
    sa.Column('material_name', sa.String(length=300), nullable=False),
    sa.Column('unit', sa.String(length=30), nullable=False),
    sa.Column('actor_id', sa.String(length=64), nullable=False),
    sa.Column('actor_name', sa.String(length=200), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
    sa.CheckConstraint('qty > 0', name='ck_issues_qty_positive'),
    sa.CheckConstraint('total_cost >= 0', name='ck_issues_total_cost_nonnegative'),
    sa.ForeignKeyConstraint(['material_id'], ['materials.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['reversal_of_issue_id'], ['issues.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['warehouse_id'], ['warehouses.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('reversal_of_issue_id'),
    sa.UniqueConstraint('source_line_id')
    )
    op.create_index('ix_issues_op_date', 'issues', ['op_date'], unique=False)
    op.create_index('ix_issues_posting_id', 'issues', ['posting_id'], unique=False)
    op.create_index('ix_issues_request_number', 'issues', ['request_number'], unique=False)
    op.create_table('ledger_entries',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('op_date', sa.Date(), nullable=False),
    sa.Column('debit', sa.String(length=10), nullable=False),
    sa.Column('credit', sa.String(length=10), nullable=False),
    sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('source_type', sa.String(length=20), nullable=False),
    sa.Column('source_id', sa.Integer(), nullable=False),
    sa.Column('material_id', sa.Integer(), nullable=True),
    sa.Column('warehouse_id', sa.Integer(), nullable=True),
    sa.Column('supplier_id', sa.Integer(), nullable=True),
    sa.Column('request_number', sa.String(length=20), nullable=True),
    sa.Column('yard_name', sa.String(length=200), nullable=True),
    sa.Column('building_name', sa.String(length=200), nullable=True),
    sa.Column('reversal_of', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
    sa.CheckConstraint('amount >= 0', name='ck_ledger_entries_amount_nonnegative'),
    sa.ForeignKeyConstraint(['material_id'], ['materials.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['reversal_of'], ['ledger_entries.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['supplier_id'], ['suppliers.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['warehouse_id'], ['warehouses.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_ledger_entries_op_date', 'ledger_entries', ['op_date'], unique=False)
    op.create_index('ix_ledger_entries_source', 'ledger_entries', ['source_type', 'source_id'], unique=False)
    op.create_table('purchase_lines',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('purchase_id', sa.Integer(), nullable=False),
    sa.Column('material_id', sa.Integer(), nullable=False),
    sa.Column('qty', sa.Numeric(precision=12, scale=3), nullable=False),
    sa.Column('qty_received', sa.Numeric(precision=12, scale=3), server_default='0', nullable=False),
    sa.Column('price', sa.Numeric(precision=14, scale=4), nullable=True),
    sa.Column('source_kind', sa.String(length=20), nullable=False),
    sa.Column('source_ref', sa.String(length=64), nullable=True),
    sa.CheckConstraint('qty > 0 AND qty_received >= 0', name='ck_purchase_lines_qty'),
    sa.ForeignKeyConstraint(['material_id'], ['materials.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['purchase_id'], ['purchases.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_purchase_lines_purchase_id'), 'purchase_lines', ['purchase_id'], unique=False)
    op.create_table('receipt_docs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('doc_type', sa.String(length=20), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('supplier_id', sa.Integer(), nullable=True),
    sa.Column('doc_number', sa.String(length=100), nullable=True),
    sa.Column('doc_date', sa.Date(), nullable=False),
    sa.Column('warehouse_id', sa.Integer(), nullable=False),
    sa.Column('purchase_id', sa.Integer(), nullable=True),
    sa.Column('attachment_media_ids', sa.JSON(), nullable=False),
    sa.Column('reversal_of_doc_id', sa.Integer(), nullable=True),
    sa.Column('actor_id', sa.String(length=64), nullable=False),
    sa.Column('actor_name', sa.String(length=200), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
    sa.Column('posted_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['purchase_id'], ['purchases.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['reversal_of_doc_id'], ['receipt_docs.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['supplier_id'], ['suppliers.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['warehouse_id'], ['warehouses.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('reversal_of_doc_id')
    )
    op.create_table('batches',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('receipt_doc_id', sa.Integer(), nullable=False),
    sa.Column('material_id', sa.Integer(), nullable=False),
    sa.Column('warehouse_id', sa.Integer(), nullable=False),
    sa.Column('op_date', sa.Date(), nullable=False),
    sa.Column('qty', sa.Numeric(precision=12, scale=3), nullable=False),
    sa.Column('qty_remaining', sa.Numeric(precision=12, scale=3), nullable=False),
    sa.Column('unit_price', sa.Numeric(precision=14, scale=4), nullable=False),
    sa.Column('total_amount', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('amount_remaining', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.Column('material_name', sa.String(length=300), nullable=False),
    sa.Column('unit', sa.String(length=30), nullable=False),
    sa.CheckConstraint('amount_remaining >= 0 AND amount_remaining <= total_amount', name='ck_batches_amount_remaining_range'),
    sa.CheckConstraint('qty > 0', name='ck_batches_qty_positive'),
    sa.CheckConstraint('qty_remaining > 0 OR amount_remaining = 0', name='ck_batches_empty_has_no_amount'),
    sa.CheckConstraint('qty_remaining >= 0 AND qty_remaining <= qty', name='ck_batches_remaining_range'),
    sa.CheckConstraint('unit_price >= 0', name='ck_batches_unit_price_nonnegative'),
    sa.ForeignKeyConstraint(['material_id'], ['materials.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['receipt_doc_id'], ['receipt_docs.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['warehouse_id'], ['warehouses.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_batches_fifo', 'batches', ['warehouse_id', 'material_id', 'op_date', 'id'], unique=False)
    op.create_index(op.f('ix_batches_receipt_doc_id'), 'batches', ['receipt_doc_id'], unique=False)
    op.create_table('issue_allocations',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('issue_id', sa.Integer(), nullable=False),
    sa.Column('batch_id', sa.Integer(), nullable=False),
    sa.Column('qty', sa.Numeric(precision=12, scale=3), nullable=False),
    sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=False),
    sa.CheckConstraint('qty > 0 AND amount >= 0', name='ck_issue_allocations_positive'),
    sa.ForeignKeyConstraint(['batch_id'], ['batches.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['issue_id'], ['issues.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_issue_allocations_batch_id'), 'issue_allocations', ['batch_id'], unique=False)
    op.create_index(op.f('ix_issue_allocations_issue_id'), 'issue_allocations', ['issue_id'], unique=False)
    _postgres_extras()


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS ledger_entries_closed_period ON ledger_entries")
        op.execute("DROP FUNCTION IF EXISTS ledger_closed_period_guard()")
    op.drop_index(op.f('ix_issue_allocations_issue_id'), table_name='issue_allocations')
    op.drop_index(op.f('ix_issue_allocations_batch_id'), table_name='issue_allocations')
    op.drop_table('issue_allocations')
    op.drop_index(op.f('ix_batches_receipt_doc_id'), table_name='batches')
    op.drop_index('ix_batches_fifo', table_name='batches')
    op.drop_table('batches')
    op.drop_table('receipt_docs')
    op.drop_index(op.f('ix_purchase_lines_purchase_id'), table_name='purchase_lines')
    op.drop_table('purchase_lines')
    op.drop_index('ix_ledger_entries_source', table_name='ledger_entries')
    op.drop_index('ix_ledger_entries_op_date', table_name='ledger_entries')
    op.drop_table('ledger_entries')
    op.drop_index('ix_issues_request_number', table_name='issues')
    op.drop_index('ix_issues_posting_id', table_name='issues')
    op.drop_index('ix_issues_op_date', table_name='issues')
    op.drop_table('issues')
    op.drop_table('inventory_lines')
    op.drop_table('purchases')
    op.drop_index(op.f('ix_materials_category_id'), table_name='materials')
    op.drop_table('materials')
    op.drop_index(op.f('ix_inventories_warehouse_id'), table_name='inventories')
    op.drop_table('inventories')
    op.drop_table('warehouses')
    op.drop_table('suppliers')
    op.drop_table('posting_rules')
    op.drop_table('periods')
    op.drop_table('material_categories')
    op.drop_table('issue_postings')
    op.drop_table('export_batches')
    op.drop_index(op.f('ix_audit_log_action'), table_name='audit_log')
    op.drop_table('audit_log')
