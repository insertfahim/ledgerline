from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from ledgerline.service import holds
from ledgerline.service.reconciliation import reconcile
from ledgerline.service.uow import UnitOfWork
from tests.integration.helpers import fund, funding_account, open_account


async def test_clean_ledger_reconciles(uow: UnitOfWork) -> None:
    usd, eur = await funding_account(uow, "USD"), await funding_account(uow, "EUR")
    a, b = await open_account(uow, "USD"), await open_account(uow, "EUR")
    await fund(uow, usd.id, a.id, 1_234)
    await fund(uow, eur.id, b.id, 999, "EUR")
    await uow.run(
        lambda s: holds.authorize(
            s,
            source=a.id,
            destination=usd.id,
            amount=34,
            currency="USD",
            description=None,
            expires_at=None,
        )
    )

    report = await uow.run_snapshot(reconcile)

    assert report.ok
    assert report.currency_totals == {"USD": 0, "EUR": 0}
    assert report.accounts_checked == 4


async def test_drift_in_cached_balances_is_detected(engine: AsyncEngine, uow: UnitOfWork) -> None:
    world = await funding_account(uow)
    alice = await open_account(uow)
    await fund(uow, world.id, alice.id, 500)
    # Simulate a bug or manual edit that bypasses the posting engine.
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE accounts SET balance = balance + 7, held = 3 WHERE id = :id"),
            {"id": alice.id},
        )

    report = await uow.run_snapshot(reconcile)

    assert not report.ok
    assert report.imbalanced_currencies == {"USD": 7}
    assert [(d.account_id, d.stored, d.expected) for d in report.balance_drift] == [
        (alice.id, 507, 500)
    ]
    assert [(d.account_id, d.stored, d.expected) for d in report.held_drift] == [(alice.id, 3, 0)]
