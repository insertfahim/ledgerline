"""Domain event payloads written to the outbox. Amounts stay integers (minor units)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ledgerline.domain.records import AccountRecord, EntryRecord, HoldRecord
from ledgerline.repository import outbox as outbox_repo


def entry_payload(entry: EntryRecord) -> dict[str, Any]:
    return {
        "entry_id": str(entry.id),
        "kind": entry.kind.value,
        "description": entry.description,
        "reverses_entry_id": str(entry.reverses_entry_id) if entry.reverses_entry_id else None,
        "refund_of_entry_id": str(entry.refund_of_entry_id) if entry.refund_of_entry_id else None,
        "posted_at": entry.posted_at.isoformat(),
        "postings": [
            {"account_id": str(p.account_id), "amount": p.amount, "currency": p.currency}
            for p in entry.postings
        ],
    }


def hold_payload(hold: HoldRecord) -> dict[str, Any]:
    return {
        "hold_id": str(hold.id),
        "status": hold.status.value,
        "source_account_id": str(hold.source_account_id),
        "destination_account_id": str(hold.destination_account_id),
        "currency": hold.currency,
        "amount": hold.amount,
        "captured_amount": hold.captured_amount,
        "capture_entry_id": str(hold.capture_entry_id) if hold.capture_entry_id else None,
    }


def account_payload(account: AccountRecord) -> dict[str, Any]:
    return {
        "account_id": str(account.id),
        "name": account.name,
        "currency": account.currency,
        "allow_negative": account.allow_negative,
    }


async def entry_posted(session: AsyncSession, entry: EntryRecord) -> None:
    await outbox_repo.enqueue(
        session,
        event_type="entry.posted",
        aggregate_type="entry",
        aggregate_id=entry.id,
        payload=entry_payload(entry),
    )


async def hold_changed(session: AsyncSession, hold: HoldRecord) -> None:
    await outbox_repo.enqueue(
        session,
        event_type=f"hold.{hold.status.value}",
        aggregate_type="hold",
        aggregate_id=hold.id,
        payload=hold_payload(hold),
    )


async def account_opened(session: AsyncSession, account: AccountRecord) -> None:
    await outbox_repo.enqueue(
        session,
        event_type="account.opened",
        aggregate_type="account",
        aggregate_id=account.id,
        payload=account_payload(account),
    )
