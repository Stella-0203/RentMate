"""Create extracted claim persistence and the source assertion claim link.

Revision ID: 0010_extracted_claims
Revises: 0009_material_stored_status
Create Date: 2026-12-02

The table stores communication and viewing triage claims only. Claim
disposition, alignment, eligibility, and archive writes arrive in later M07
batches. target_item_code/target_item_name/condition_label are nullable
alignment hints; they do not associate or confirm an information item.

Both sides of the Claim <-> SourceAssertion link are deferred so one
transaction can create or remove the pair without relaxing audit relations.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import conv

from app.db.checks import (
    CLAIM_CARRIER_CHECK,
    CLAIM_CONFIDENCE_CHECK,
    CLAIM_DISPOSED_CHECK,
    CLAIM_DISPOSITION_CHECK,
    CLAIM_DISPOSITION_REFERENCE_CHECK,
    CLAIM_SOURCE_TYPE_CHECK,
    CLAIM_TYPE_CHECK,
)

revision: str = "0010_extracted_claims"
down_revision: str | None = "0009_material_stored_status"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "extracted_claims",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "property_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "properties.id",
                name="fk_extracted_claims_property_id_properties",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("source_type", sa.String(length=24), nullable=False),
        sa.Column(
            "communication_version_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "communication_versions.id",
                name="fk_extracted_claims_comm_version_id",
                ondelete="RESTRICT",
            ),
            nullable=True,
        ),
        sa.Column(
            "viewing_observation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "viewing_observations.id",
                name="fk_extracted_claims_view_obs_id",
                ondelete="RESTRICT",
            ),
            nullable=True,
        ),
        sa.Column("claim_type", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("original_content", sa.Text(), nullable=True),
        sa.Column("excerpt", sa.Text(), nullable=False),
        sa.Column("locator", postgresql.JSONB(), nullable=True),
        sa.Column("confidence", sa.Numeric(precision=4, scale=3), nullable=True),
        sa.Column("uncertainty_note", sa.Text(), nullable=True),
        sa.Column("target_item_code", sa.String(length=64), nullable=True),
        sa.Column("target_item_name", sa.String(length=120), nullable=True),
        sa.Column("condition_label", sa.String(length=200), nullable=True),
        sa.Column(
            "disposition",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "resulting_item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "information_items.id",
                name="fk_extracted_claims_result_item_id",
                deferrable=True,
                initially="DEFERRED",
            ),
            nullable=True,
        ),
        sa.Column(
            "resulting_assertion_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "source_assertions.id",
                name="fk_extracted_claims_result_assertion_id",
                deferrable=True,
                initially="DEFERRED",
            ),
            nullable=True,
        ),
        sa.Column(
            "resulting_issue_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "issues.id",
                name="fk_extracted_claims_result_issue_id",
                deferrable=True,
                initially="DEFERRED",
            ),
            nullable=True,
        ),
        sa.Column(
            "disposed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_extracted_claims_disposed_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("disposed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "agent_job_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "agent_jobs.id",
                name="fk_extracted_claims_agent_job_id_agent_jobs",
                ondelete="RESTRICT",
            ),
            nullable=True,
        ),
        sa.Column("content_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("dedupe_key", sa.String(length=200), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(CLAIM_SOURCE_TYPE_CHECK, name=conv("ck_extracted_claims_source_type")),
        sa.CheckConstraint(CLAIM_CARRIER_CHECK, name=conv("ck_extracted_claims_carrier")),
        sa.CheckConstraint(CLAIM_TYPE_CHECK, name=conv("ck_extracted_claims_claim_type")),
        sa.CheckConstraint(CLAIM_DISPOSITION_CHECK, name=conv("ck_extracted_claims_disposition")),
        sa.CheckConstraint(
            CLAIM_DISPOSITION_REFERENCE_CHECK,
            name=conv("ck_extracted_claims_disposition_refs"),
        ),
        sa.CheckConstraint(CLAIM_DISPOSED_CHECK, name=conv("ck_extracted_claims_disposed")),
        sa.CheckConstraint(CLAIM_CONFIDENCE_CHECK, name=conv("ck_extracted_claims_confidence")),
    )
    op.create_index(
        "ix_extracted_claims_property_id_disposition",
        "extracted_claims",
        ["property_id", "disposition"],
    )
    op.create_index(
        "ix_extracted_claims_property_id_created_at",
        "extracted_claims",
        ["property_id", sa.text("created_at DESC")],
    )
    op.create_index("ix_extracted_claims_agent_job_id", "extracted_claims", ["agent_job_id"])
    op.create_index(
        "ix_extracted_claims_comm_version_job",
        "extracted_claims",
        ["communication_version_id", "agent_job_id"],
    )
    op.create_index(
        "ix_extracted_claims_view_obs_job",
        "extracted_claims",
        ["viewing_observation_id", "agent_job_id"],
    )
    op.create_index(
        "ix_extracted_claims_property_target_code",
        "extracted_claims",
        ["property_id", "target_item_code"],
    )
    op.create_index(
        "ux_extracted_claims_comm_job_hash",
        "extracted_claims",
        ["agent_job_id", "content_hash"],
        unique=True,
        postgresql_where=sa.text("communication_version_id IS NOT NULL"),
    )
    op.create_index(
        "ux_extracted_claims_view_job_hash",
        "extracted_claims",
        ["agent_job_id", "content_hash"],
        unique=True,
        postgresql_where=sa.text("viewing_observation_id IS NOT NULL"),
    )

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM source_assertions WHERE origin_claim_id IS NOT NULL) THEN
                RAISE EXCEPTION
                    'source_assertions.origin_claim_id has values but extracted_claims was created empty';
            END IF;
            IF EXISTS (
                SELECT 1
                FROM source_assertions AS assertion
                WHERE assertion.viewing_observation_id IS NOT NULL
                  AND NOT EXISTS (
                      SELECT 1
                      FROM viewing_observations AS observation
                      WHERE observation.id = assertion.viewing_observation_id
                  )
            ) THEN
                RAISE EXCEPTION
                    'source_assertions.viewing_observation_id has orphan values';
            END IF;
        END
        $$;
        """
    )
    op.create_foreign_key(
        "fk_source_assertions_origin_claim_id",
        "source_assertions",
        "extracted_claims",
        ["origin_claim_id"],
        ["id"],
        deferrable=True,
        initially="DEFERRED",
    )
    op.create_foreign_key(
        "fk_source_assertions_viewing_obs_id",
        "source_assertions",
        "viewing_observations",
        ["viewing_observation_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    # Dropping the claim table would destroy claim data and leave any
    # source_assertions.origin_claim_id pointing at a table that no longer
    # exists. Refuse the destructive downgrade instead of silently creating
    # dangling provenance. The check runs inside Alembic's transaction, so a
    # refusal leaves both data and schema at 0010.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM extracted_claims) THEN
                RAISE EXCEPTION
                    'cannot downgrade 0010_extracted_claims while extracted_claims contains data; '
                    'export or remove claims before downgrading';
            END IF;
            IF EXISTS (
                SELECT 1 FROM source_assertions WHERE origin_claim_id IS NOT NULL
            ) THEN
                RAISE EXCEPTION
                    'cannot downgrade 0010_extracted_claims while '
                    'source_assertions.origin_claim_id contains values; '
                    'clear the claim links before downgrading';
            END IF;
        END
        $$;
        """
    )
    op.drop_constraint(
        "fk_source_assertions_viewing_obs_id",
        "source_assertions",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_source_assertions_origin_claim_id",
        "source_assertions",
        type_="foreignkey",
    )
    op.drop_table("extracted_claims")
