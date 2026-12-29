"""initial

Revision ID: 0001
Revises: 
Create Date: 2026-12-16 16:07:58.882533

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0001'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('accounts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('balance', sa.Numeric(precision=19, scale=4), server_default='0', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("balance >= 0 AND balance <> 'NaN'", name='valid_balance'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('bank_charges',
    sa.Column('payment_id', sa.Uuid(), nullable=False),
    sa.Column('amount', sa.Numeric(precision=19, scale=4), nullable=False),
    sa.Column('status', sa.String(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("amount > 0 AND amount <> 'NaN'", name='valid_charge'),
    sa.CheckConstraint("status IN ('SUCCEEDED','FAILED')", name='bank_result'),
    sa.PrimaryKeyConstraint('payment_id')
    )
    op.create_table('idempotency_keys',
    sa.Column('key', sa.String(length=255), nullable=False),
    sa.Column('payload_hash', sa.String(length=64), nullable=False),
    sa.Column('status', sa.String(), server_default='IN_PROGRESS', nullable=False),
    sa.Column('response_code', sa.Integer(), nullable=True),
    sa.Column('response_body', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(status = 'IN_PROGRESS' AND response_code IS NULL AND response_body IS NULL) OR (status = 'COMPLETED' AND response_code IS NOT NULL AND response_code BETWEEN 100 AND 599 AND response_body IS NOT NULL)", name='valid_cache'),
    sa.CheckConstraint("payload_hash ~ '^[0-9a-f]{64}$'", name='sha256_hex'),
    sa.PrimaryKeyConstraint('key')
    )
    op.create_table('payments',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('idempotency_key', sa.String(length=255), nullable=False),
    sa.Column('from_account_id', sa.Integer(), nullable=False),
    sa.Column('to_account_id', sa.Integer(), nullable=False),
    sa.Column('amount', sa.Numeric(precision=19, scale=4), nullable=False),
    sa.Column('status', sa.String(), server_default='INITIATED', nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("amount > 0 AND amount <> 'NaN'", name='valid_amount'),
    sa.CheckConstraint("status IN ('INITIATED','PROCESSING','SUCCEEDED','FAILED')", name='valid_status'),
    sa.CheckConstraint('from_account_id <> to_account_id', name='distinct_accounts'),
    sa.ForeignKeyConstraint(['from_account_id'], ['accounts.id'], ),
    sa.ForeignKeyConstraint(['idempotency_key'], ['idempotency_keys.key'], ),
    sa.ForeignKeyConstraint(['to_account_id'], ['accounts.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('idempotency_key')
    )
    op.create_index('ix_reconciliation', 'payments', ['status', 'updated_at'], unique=False)
    op.create_table('ledger_entries',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('payment_id', sa.Uuid(), nullable=False),
    sa.Column('account_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('signed_amount', sa.Numeric(precision=19, scale=4), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("signed_amount <> 'NaN' AND ((kind = 'DEBIT' AND signed_amount < 0) OR (kind = 'CREDIT' AND signed_amount > 0))", name='valid_side'),
    sa.ForeignKeyConstraint(['account_id'], ['accounts.id'], ),
    sa.ForeignKeyConstraint(['payment_id'], ['payments.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('payment_id', 'kind', name='one_entry_per_side')
    )


    op.execute("""
        CREATE FUNCTION guard_payment() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'INSERT' THEN
            IF NEW.status <> 'INITIATED' THEN
              RAISE EXCEPTION 'Invalid initial status' USING ERRCODE = '23514';
            END IF;
          ELSE
            IF (NEW.id, NEW.idempotency_key, NEW.from_account_id, NEW.to_account_id, NEW.amount)
               IS DISTINCT FROM
               (OLD.id, OLD.idempotency_key, OLD.from_account_id, OLD.to_account_id, OLD.amount)
               OR (NEW.status <> OLD.status AND NOT (
                 (OLD.status = 'INITIATED' AND NEW.status = 'PROCESSING') OR
                 (OLD.status = 'PROCESSING' AND NEW.status IN ('SUCCEEDED','FAILED'))
               )) THEN
              RAISE EXCEPTION 'Invalid payment change' USING ERRCODE = '23514';
            END IF;
            NEW.updated_at = clock_timestamp();
          END IF;
          RETURN NEW;
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER payment_guard BEFORE INSERT OR UPDATE ON payments
        FOR EACH ROW EXECUTE FUNCTION guard_payment()
    """)
    op.execute("""
        CREATE FUNCTION check_pair() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
          pid uuid;
          p payments%ROWTYPE;
          total integer;
          matched integer;
        BEGIN
          IF TG_OP <> 'INSERT' AND TG_TABLE_NAME = 'ledger_entries' THEN
            RAISE EXCEPTION 'Ledger is append-only' USING ERRCODE = '23514';
          END IF;
          IF TG_TABLE_NAME = 'payments' THEN
            pid := NEW.id;
          ELSE
            pid := NEW.payment_id;
          END IF;
          SELECT * INTO STRICT p FROM payments WHERE id = pid;
          SELECT count(*), count(*) FILTER (WHERE
            (account_id = p.from_account_id AND signed_amount = -p.amount) OR
            (account_id = p.to_account_id AND signed_amount = p.amount))
          INTO total, matched FROM ledger_entries WHERE payment_id = pid;
          IF (p.status = 'SUCCEEDED' AND matched <> 2)
             OR (p.status <> 'SUCCEEDED' AND total <> 0) THEN
            RAISE EXCEPTION 'Invalid posting pair' USING ERRCODE = '23514';
          END IF;
          RETURN NULL;
        END $$;
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER payment_pair AFTER UPDATE OF status ON payments
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        WHEN (NEW.status = 'SUCCEEDED') EXECUTE FUNCTION check_pair()
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER ledger_pair AFTER INSERT OR UPDATE OR DELETE ON ledger_entries
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_pair()
    """)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('ledger_entries')
    op.drop_index('ix_reconciliation', table_name='payments')
    op.drop_table('payments')
    op.drop_table('idempotency_keys')
    op.drop_table('bank_charges')
    op.drop_table('accounts')
    op.execute("DROP FUNCTION check_pair()")
    op.execute("DROP FUNCTION guard_payment()")
