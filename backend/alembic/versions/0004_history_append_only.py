"""Reject ordinary updates and deletes of information history.

Revision ID: 0004_history_append_only
Revises: 0003_information_items
Create Date: 2026-11-30

The maintenance flag is transaction-local. A committed transaction does not
keep it on the connection.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004_history_append_only"
down_revision: str | None = "0003_information_items"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION reject_information_history_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF current_setting('rentmate.history_maintenance', true) IS DISTINCT FROM 'on' THEN
                RAISE EXCEPTION
                    'information_history is append-only; % is refused without a transaction-local maintenance flag',
                    TG_OP;
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_information_history_append_only
        BEFORE UPDATE OR DELETE ON information_history
        FOR EACH ROW
        EXECUTE FUNCTION reject_information_history_mutation()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_information_history_append_only ON information_history")
    op.execute("DROP FUNCTION IF EXISTS reject_information_history_mutation()")
