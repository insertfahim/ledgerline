"""Initial ledger schema, invariants and immutability triggers.

Revision ID: 0001
Revises:
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ENTRY_KINDS = "'manual','transfer','hold_capture','refund','reversal'"
HOLD_STATUSES = "'pending','captured','voided','expired'"


def _created_at(name: str = "created_at") -> sa.Column[sa.DateTime]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _create_accounts() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("allow_negative", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("balance", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("held", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        _created_at(),
        _created_at("updated_at"),
        sa.UniqueConstraint("id", "currency", name="uq_accounts_id_currency"),
        sa.CheckConstraint("held >= 0", name="ck_accounts_held_non_negative"),
        sa.CheckConstraint(
            "allow_negative OR balance - held >= 0", name="ck_accounts_no_overdraft"
        ),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_accounts_currency_format"),
    )


def _create_entries_and_postings() -> None:
    op.create_table(
        "journal_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column(
            "reverses_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id"),
            unique=True,
        ),
        sa.Column(
            "refund_of_entry_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("journal_entries.id")
        ),
        _created_at("posted_at"),
        sa.CheckConstraint(f"kind IN ({ENTRY_KINDS})", name="ck_journal_entries_kind"),
    )
    op.create_index("ix_journal_entries_refund_of", "journal_entries", ["refund_of_entry_id"])
    op.create_table(
        "postings",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id"),
            nullable=False,
        ),
        sa.Column("account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        _created_at("posted_at"),
        sa.CheckConstraint("amount <> 0", name="ck_postings_amount_non_zero"),
        sa.ForeignKeyConstraint(
            ["account_id", "currency"],
            ["accounts.id", "accounts.currency"],
            name="fk_postings_account_currency",
        ),
    )
    op.create_index("ix_postings_account_time", "postings", ["account_id", "posted_at", "id"])
    op.create_index("ix_postings_entry", "postings", ["entry_id"])


def _create_holds() -> None:
    op.create_table(
        "holds",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("source_account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("destination_account_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("captured_amount", sa.BigInteger()),
        sa.Column(
            "capture_entry_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("journal_entries.id")
        ),
        sa.Column("description", sa.Text()),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        _created_at(),
        _created_at("updated_at"),
        sa.CheckConstraint("amount > 0", name="ck_holds_amount_positive"),
        sa.CheckConstraint(f"status IN ({HOLD_STATUSES})", name="ck_holds_status"),
        sa.CheckConstraint(
            "captured_amount IS NULL OR (captured_amount > 0 AND captured_amount <= amount)",
            name="ck_holds_captured_amount",
        ),
        sa.CheckConstraint(
            "source_account_id <> destination_account_id", name="ck_holds_distinct_accounts"
        ),
        sa.ForeignKeyConstraint(
            ["source_account_id", "currency"],
            ["accounts.id", "accounts.currency"],
            name="fk_holds_source_currency",
        ),
        sa.ForeignKeyConstraint(
            ["destination_account_id", "currency"],
            ["accounts.id", "accounts.currency"],
            name="fk_holds_destination_currency",
        ),
    )
    op.create_index(
        "ix_holds_pending_expiry",
        "holds",
        ["expires_at"],
        postgresql_where=sa.text("status = 'pending' AND expires_at IS NOT NULL"),
    )


def _create_idempotency_and_messaging() -> None:
    op.create_table(
        "idempotency_keys",
        sa.Column("key", sa.String(255), primary_key=True),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("response_status", sa.Integer()),
        sa.Column("response_body", postgresql.JSONB()),
        _created_at(),
    )
    op.create_index("ix_idempotency_keys_created_at", "idempotency_keys", ["created_at"])
    op.create_table(
        "outbox",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False, unique=True),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("aggregate_type", sa.String(32), nullable=False),
        sa.Column("aggregate_id", sa.String(64), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        _created_at(),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_error", sa.Text()),
    )
    op.create_index(
        "ix_outbox_unpublished", "outbox", ["id"], postgresql_where=sa.text("published_at IS NULL")
    )
    op.create_table(
        "processed_events",
        sa.Column("consumer", sa.String(64), primary_key=True),
        sa.Column("event_id", postgresql.UUID(as_uuid=True), primary_key=True),
        _created_at("processed_at"),
    )


# --- Database-enforced invariants -------------------------------------------------------
# These are defence in depth: the service layer validates first, but a bug, a manual
# psql session or a future code path still cannot commit an unbalanced or edited ledger.

FORBID_MUTATION = """
CREATE FUNCTION ledgerline_forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only: % is not allowed', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$;
"""

CHECK_ENTRY_BALANCED = """
CREATE FUNCTION ledgerline_check_entry_balanced() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    target uuid;
    leg_count integer;
    bad_currency text;
BEGIN
    IF TG_TABLE_NAME = 'postings' THEN
        target := NEW.entry_id;
    ELSE
        target := NEW.id;
    END IF;
    SELECT count(*) INTO leg_count FROM postings WHERE entry_id = target;
    IF leg_count < 2 THEN
        RAISE EXCEPTION 'journal entry % has % posting(s); at least 2 required',
            target, leg_count USING ERRCODE = 'check_violation';
    END IF;
    SELECT currency INTO bad_currency FROM postings WHERE entry_id = target
        GROUP BY currency HAVING sum(amount) <> 0 LIMIT 1;
    IF bad_currency IS NOT NULL THEN
        RAISE EXCEPTION 'journal entry % is unbalanced in %', target, bad_currency
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;
"""

TRIGGERS = [
    """CREATE TRIGGER journal_entries_append_only BEFORE UPDATE OR DELETE ON journal_entries
       FOR EACH ROW EXECUTE FUNCTION ledgerline_forbid_mutation()""",
    """CREATE TRIGGER postings_append_only BEFORE UPDATE OR DELETE ON postings
       FOR EACH ROW EXECUTE FUNCTION ledgerline_forbid_mutation()""",
    # Deferred to COMMIT so that the entry row and all its postings can be inserted first.
    """CREATE CONSTRAINT TRIGGER postings_balanced AFTER INSERT ON postings
       DEFERRABLE INITIALLY DEFERRED
       FOR EACH ROW EXECUTE FUNCTION ledgerline_check_entry_balanced()""",
    """CREATE CONSTRAINT TRIGGER journal_entries_have_postings AFTER INSERT ON journal_entries
       DEFERRABLE INITIALLY DEFERRED
       FOR EACH ROW EXECUTE FUNCTION ledgerline_check_entry_balanced()""",
]


def upgrade() -> None:
    _create_accounts()
    _create_entries_and_postings()
    _create_holds()
    _create_idempotency_and_messaging()
    op.execute(FORBID_MUTATION)
    op.execute(CHECK_ENTRY_BALANCED)
    for statement in TRIGGERS:
        op.execute(statement)


def downgrade() -> None:
    for table in (
        "processed_events",
        "outbox",
        "idempotency_keys",
        "holds",
        "postings",
        "journal_entries",
        "accounts",
    ):
        op.drop_table(table)
    op.execute("DROP FUNCTION ledgerline_check_entry_balanced()")
    op.execute("DROP FUNCTION ledgerline_forbid_mutation()")
