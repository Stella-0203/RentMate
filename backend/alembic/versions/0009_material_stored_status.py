"""Add the terminal ``stored`` parse status for image materials.

Revision ID: 0009_material_stored_status
Revises: 0008_issues
Create Date: 2026-12-02

Image materials are saved without parsing, extraction, or an AgentJob. They
must not stay ``pending`` forever, and they must not pretend to be ``parsed``
(which means a text representation exists and extraction may run). This
revision adds the terminal ``stored`` value and backfills legacy image rows
that were left at ``pending``.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009_material_stored_status"
down_revision: str | None = "0008_issues"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_CHECK = "parse_status IN ('pending', 'parsed', 'parse_failed', 'extraction_failed')"
_NEW_CHECK = (
    "parse_status IN ('pending', 'parsed', 'parse_failed', 'extraction_failed', 'stored')"
)


def upgrade() -> None:
    op.drop_constraint(op.f("ck_materials_parse_status"), "materials", type_="check")
    op.execute(
        """
        UPDATE materials
        SET parse_status = 'stored',
            parse_error = NULL
        WHERE material_type = 'image'
          AND parse_status = 'pending'
        """
    )
    op.create_check_constraint(op.f("ck_materials_parse_status"), "materials", _NEW_CHECK)


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM materials WHERE parse_status = 'stored') THEN
                RAISE EXCEPTION
                    'materials.parse_status still contains stored; migrate those rows before downgrade';
            END IF;
        END
        $$;
        """
    )
    op.drop_constraint(op.f("ck_materials_parse_status"), "materials", type_="check")
    op.create_check_constraint(op.f("ck_materials_parse_status"), "materials", _OLD_CHECK)
