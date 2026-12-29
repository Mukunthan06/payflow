from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app.db import Session
from app.models import Account, IdempotencyKey, LedgerEntry, Payment

pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest.mark.parametrize("case", ["valid", "missing", "wrong_amount", "duplicate", "skip"])
async def test_posting_constraints(case):
    # Force commit-time checks inside a transaction that always rolls back.
    async with Session() as session:
        a, b = Account(balance=Decimal("9.0000")), Account()
        key = IdempotencyKey(key=str(uuid4()), payload_hash="a" * 64)
        session.add_all([a, b, key])
        await session.flush()
        payment = Payment(from_account_id=a.id, to_account_id=b.id,
                          amount=Decimal("1.2345"), idempotency_key=key.key)
        session.add(payment)
        await session.flush()
        if case == "skip":
            payment.status = "SUCCEEDED"
            with pytest.raises(IntegrityError, match="Invalid payment change"):
                await session.flush()
            return
        payment.status = "PROCESSING"
        await session.flush()
        payment.status = "SUCCEEDED"
        await session.flush()

        def debit():
            return LedgerEntry(payment_id=payment.id, account_id=a.id,
                               kind="DEBIT", signed_amount=-payment.amount)

        session.add(debit())
        if case == "duplicate":
            session.add(debit())
            with pytest.raises(IntegrityError, match="one_entry_per_side"):
                await session.flush()
            return
        if case != "missing":
            amount = Decimal("1.2344") if case == "wrong_amount" else payment.amount
            session.add(LedgerEntry(payment_id=payment.id, account_id=b.id,
                                    kind="CREDIT", signed_amount=amount))
        await session.flush()
        check = text("SET CONSTRAINTS ALL IMMEDIATE")
        if case != "valid":
            with pytest.raises(IntegrityError, match="Invalid posting pair"):
                await session.execute(check)
            return
        await session.execute(check)
        total = await session.scalar(select(func.sum(LedgerEntry.signed_amount))
                                     .where(LedgerEntry.payment_id == payment.id))
        assert isinstance(total, Decimal) and total == Decimal("0.0000")
