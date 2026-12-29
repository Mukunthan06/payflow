from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, Index, Numeric, String,
    UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    type_annotation_map = {Decimal: Numeric(19, 4), datetime: DateTime(timezone=True)}


class Timestamped:
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Account(Timestamped, Base):
    __tablename__ = "accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    balance: Mapped[Decimal] = mapped_column(server_default="0")
    __table_args__ = (
        CheckConstraint("balance >= 0 AND balance <> 'NaN'", name="valid_balance"),
    )


class IdempotencyKey(Timestamped, Base):
    __tablename__ = "idempotency_keys"
    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    payload_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(server_default="IN_PROGRESS")
    response_code: Mapped[int | None]
    response_body: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    __table_args__ = (
        CheckConstraint("payload_hash ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
        CheckConstraint(
            "(status = 'IN_PROGRESS' AND response_code IS NULL AND response_body IS NULL)"
            " OR (status = 'COMPLETED' AND response_code IS NOT NULL"
            " AND response_code BETWEEN 100 AND 599 AND response_body IS NOT NULL)",
            name="valid_cache",
        ),
    )


class Payment(Timestamped, Base):
    __tablename__ = "payments"
    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    idempotency_key: Mapped[str] = mapped_column(ForeignKey("idempotency_keys.key"), unique=True)
    from_account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    to_account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    amount: Mapped[Decimal]
    status: Mapped[str] = mapped_column(server_default="INITIATED")
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
    __table_args__ = (
        CheckConstraint("amount > 0 AND amount <> 'NaN'", name="valid_amount"),
        CheckConstraint("from_account_id <> to_account_id", name="distinct_accounts"),
        CheckConstraint(
            "status IN ('INITIATED','PROCESSING','SUCCEEDED','FAILED')", name="valid_status"
        ),
        Index("ix_reconciliation", "status", "updated_at"),
    )


class LedgerEntry(Timestamped, Base):
    __tablename__ = "ledger_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    payment_id: Mapped[UUID] = mapped_column(ForeignKey("payments.id"))
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    kind: Mapped[str]
    signed_amount: Mapped[Decimal]
    __table_args__ = (
        UniqueConstraint("payment_id", "kind", name="one_entry_per_side"),
        CheckConstraint(
            "signed_amount <> 'NaN' AND ((kind = 'DEBIT' AND signed_amount < 0)"
            " OR (kind = 'CREDIT' AND signed_amount > 0))", name="valid_side"
        ),
    )


class BankCharge(Timestamped, Base):
    __tablename__ = "bank_charges"
    payment_id: Mapped[UUID] = mapped_column(primary_key=True)
    amount: Mapped[Decimal]
    status: Mapped[str]
    __table_args__ = (
        CheckConstraint("amount > 0 AND amount <> 'NaN'", name="valid_charge"),
        CheckConstraint("status IN ('SUCCEEDED','FAILED')", name="bank_result"),
    )
