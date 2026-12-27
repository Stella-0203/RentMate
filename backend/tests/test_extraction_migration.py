"""M07-A schema, constraint, and FK behavior on the isolated rentmate_test DB.

The module fails rather than touching a development database. It requires the
test DB to be at 0010_extracted_claims.
"""

import hashlib
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import Settings
from app.modules.agent.commitments import M06CommunicationSource
from app.modules.agent.gateway import AgentGateway, FakeMaterialModel
from app.modules.agent.jobs import ClaimedJob
from app.modules.agent.schemas import CandidateLocator, Claim, Claims
from app.db.models import import_all_models
from app.modules.extraction.domain import ClaimSource
from app.modules.extraction.models import ExtractedClaim
from app.modules.extraction.queries import ClaimQuery
from app.modules.extraction.service import persist_from_job
from app.shared.errors import AppError
from _ai_auth_support import TEST_FINGERPRINT, TEST_GENERATION
from app.worker_main import (
    register_extract_commitments_handler,
    register_organize_observation_handler,
    run_claim_iteration,
)

import_all_models()


@pytest.fixture(scope="module")
def engine():
    url = os.environ.get("DATABASE_URL")
    assert url, "DATABASE_URL must be set for M07-A migration tests"
    engine = create_engine(url, pool_pre_ping=True)
    with engine.connect() as connection:
        database = connection.execute(text("SELECT current_database()")).scalar_one()
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    if database != "rentmate_test":
        pytest.fail(f"M07-A tests must run on rentmate_test, got {database}")
    if version not in {"0010_extracted_claims", "0011_verification", "0012_verification_recheck", "0013_contract_job_unique", "0014_comparison", "0015_comparison_idempotency", "0016_role_grants", "0017_extract_job_active", "0018_ai_task_authorization"}:
        pytest.fail(f"M07-A tests require 0010_extracted_claims or newer, got {version}")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def seeded(engine):
    ids = {name: uuid.uuid4() for name in (
        "user_id", "plan_id", "property_id", "item_id", "communication_id",
        "version_id", "viewing_id", "observation_id", "comm_job_id",
        "comm_job_2_id", "view_job_id",
    )}
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO users (id, email, password_hash, display_name, role, status) "
                "VALUES (:id, :email, 'test-only-not-a-real-hash', 'M07 Tester', 'user', 'active')"
            ),
            {"id": ids["user_id"], "email": f"m07-{ids['user_id']}@example.com"},
        )
        connection.execute(
            text("INSERT INTO rental_plans (id, user_id, name) VALUES (:id, :uid, 'm07-plan')"),
            {"id": ids["plan_id"], "uid": ids["user_id"]},
        )
        connection.execute(
            text("INSERT INTO properties (id, plan_id, name) VALUES (:id, :pid, 'm07-property')"),
            {"id": ids["property_id"], "pid": ids["plan_id"]},
        )
        connection.execute(
            text(
                "INSERT INTO information_items (id, property_id, name, category, nature) "
                "VALUES (:id, :pid, '租金', 'cost', 'fact')"
            ),
            {"id": ids["item_id"], "pid": ids["property_id"]},
        )
        connection.execute(
            text(
                "INSERT INTO communication_records (id, property_id, occurred_at, current_version_no) "
                "VALUES (:id, :pid, now(), 1)"
            ),
            {"id": ids["communication_id"], "pid": ids["property_id"]},
        )
        connection.execute(
            text(
                "INSERT INTO communication_versions "
                "(id, record_id, version_no, content, change_type, created_by) "
                "VALUES (:id, :rid, 1, '沟通原文', 'create', :uid)"
            ),
            {"id": ids["version_id"], "rid": ids["communication_id"], "uid": ids["user_id"]},
        )
        connection.execute(
            text(
                "INSERT INTO viewing_records (id, property_id, viewed_at, checklist) "
                "VALUES (:id, :pid, now(), '[]'::jsonb)"
            ),
            {"id": ids["viewing_id"], "pid": ids["property_id"]},
        )
        connection.execute(
            text(
                "INSERT INTO viewing_observations (id, viewing_record_id, content, observed_at) "
                "VALUES (:id, :vid, '观察原文', now())"
            ),
            {"id": ids["observation_id"], "vid": ids["viewing_id"]},
        )
        for job_id, task_type, target_type, target_id, key in (
            (ids["comm_job_id"], "extract_commitments", "communication_version", ids["version_id"], "m07-comm-1"),
            (ids["comm_job_2_id"], "extract_commitments", "communication_version", ids["version_id"], "m07-comm-2"),
            (ids["view_job_id"], "organize_observation", "viewing_record", ids["viewing_id"], "m07-view-1"),
        ):
            connection.execute(
                text(
                    "INSERT INTO agent_jobs "
                    "(id, user_id, plan_id, task_type, target_type, target_id, status, payload, "
                    "enqueue_key, finished_at) "
                    "VALUES (:id, :uid, :plan, :task, :target_type, :target_id, 'succeeded', "
                    "'{}'::jsonb, :key, now())"
                ),
                {
                    "id": job_id,
                    "uid": ids["user_id"],
                    "plan": ids["plan_id"],
                    "task": task_type,
                    "target_type": target_type,
                    "target_id": target_id,
                    "key": key,
                },
            )
    try:
        yield ids
    finally:
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('rentmate.history_maintenance', 'on', true)"))
            connection.execute(
                text("DELETE FROM source_assertions WHERE item_id = :iid"),
                {"iid": ids["item_id"]},
            )
            connection.execute(
                text("DELETE FROM extracted_claims WHERE property_id = :pid"),
                {"pid": ids["property_id"]},
            )
            connection.execute(
                text("DELETE FROM agent_jobs WHERE user_id = :uid"),
                {"uid": ids["user_id"]},
            )
            connection.execute(
                text("DELETE FROM viewing_observations WHERE viewing_record_id = :vid"),
                {"vid": ids["viewing_id"]},
            )
            connection.execute(
                text("DELETE FROM viewing_records WHERE id = :vid"),
                {"vid": ids["viewing_id"]},
            )
            connection.execute(
                text("DELETE FROM communication_versions WHERE record_id = :cid"),
                {"cid": ids["communication_id"]},
            )
            connection.execute(
                text("DELETE FROM communication_records WHERE id = :cid"),
                {"cid": ids["communication_id"]},
            )
            connection.execute(
                text("DELETE FROM information_items WHERE id = :iid"),
                {"iid": ids["item_id"]},
            )
            connection.execute(
                text("DELETE FROM properties WHERE id = :pid"),
                {"pid": ids["property_id"]},
            )
            connection.execute(
                text("DELETE FROM rental_plans WHERE id = :pid"),
                {"pid": ids["plan_id"]},
            )
            connection.execute(
                text("DELETE FROM users WHERE id = :uid"),
                {"uid": ids["user_id"]},
            )


def _hash() -> str:
    return hashlib.sha256(uuid.uuid4().bytes).hexdigest()


def _claim_values(seeded, **overrides):
    values = {
        "id": uuid.uuid4(),
        "property_id": seeded["property_id"],
        "source_type": "communication",
        "communication_version_id": seeded["version_id"],
        "viewing_observation_id": None,
        "claim_type": "commitment",
        "content": "承诺内容",
        "original_content": None,
        "excerpt": "原文摘录",
        "locator": "{}",
        "confidence": None,
        "uncertainty_note": None,
        "target_item_code": None,
        "target_item_name": None,
        "condition_label": None,
        "disposition": "pending",
        "resulting_item_id": None,
        "resulting_assertion_id": None,
        "resulting_issue_id": None,
        "disposed_by": None,
        "disposed_at": None,
        "agent_job_id": seeded["comm_job_id"],
        "content_hash": _hash(),
        "dedupe_key": None,
    }
    values.update(overrides)
    return values


def _insert_claim(engine, values):
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO extracted_claims "
                "(id, property_id, source_type, communication_version_id, viewing_observation_id, "
                "claim_type, content, original_content, excerpt, locator, confidence, "
                "uncertainty_note, target_item_code, target_item_name, condition_label, "
                "disposition, resulting_item_id, resulting_assertion_id, resulting_issue_id, "
                "disposed_by, disposed_at, agent_job_id, content_hash, dedupe_key) "
                "VALUES (:id, :property_id, :source_type, :communication_version_id, "
                ":viewing_observation_id, :claim_type, :content, :original_content, :excerpt, "
                "CAST(:locator AS jsonb), :confidence, :uncertainty_note, :target_item_code, "
                ":target_item_name, :condition_label, :disposition, :resulting_item_id, "
                ":resulting_assertion_id, :resulting_issue_id, :disposed_by, :disposed_at, "
                ":agent_job_id, :content_hash, :dedupe_key)"
            ),
            values,
        )


def test_migration_head_and_schema(engine) -> None:
    config = Config("alembic.ini")
    assert ScriptDirectory.from_config(config).get_heads() == ["0018_ai_task_authorization"]
    inspector = inspect(engine)
    assert "extracted_claims" in inspector.get_table_names()
    columns = {column["name"] for column in inspector.get_columns("extracted_claims")}
    assert columns == {column.name for column in ExtractedClaim.__table__.columns}
    checks = {row["name"] for row in inspector.get_check_constraints("extracted_claims")}
    assert {
        "ck_extracted_claims_source_type",
        "ck_extracted_claims_carrier",
        "ck_extracted_claims_claim_type",
        "ck_extracted_claims_disposition",
        "ck_extracted_claims_disposition_refs",
        "ck_extracted_claims_disposed",
        "ck_extracted_claims_confidence",
    } <= checks
    indexes = {row["name"]: row for row in inspector.get_indexes("extracted_claims")}
    assert "ux_extracted_claims_comm_job_hash" in indexes
    assert "ux_extracted_claims_view_job_hash" in indexes
    fks = {row["name"]: row for row in inspector.get_foreign_keys("extracted_claims")}
    assert fks["fk_extracted_claims_agent_job_id_agent_jobs"]["options"].get("ondelete") == "RESTRICT"
    assert fks["fk_extracted_claims_view_obs_id"]["referred_table"] == "viewing_observations"
    assertion_fks = {
        row["name"]: row for row in inspector.get_foreign_keys("source_assertions")
    }
    assert "fk_source_assertions_origin_claim_id" in assertion_fks
    assert "fk_source_assertions_viewing_obs_id" in assertion_fks


def test_valid_communication_and_viewing_claims(engine, seeded) -> None:
    comm = _claim_values(seeded)
    view = _claim_values(
        seeded,
        source_type="viewing_observation",
        communication_version_id=None,
        viewing_observation_id=seeded["observation_id"],
        agent_job_id=seeded["view_job_id"],
    )
    _insert_claim(engine, comm)
    _insert_claim(engine, view)
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT source_type FROM extracted_claims WHERE property_id = :pid ORDER BY source_type"),
            {"pid": seeded["property_id"]},
        ).scalars().all()
    assert rows == ["communication", "viewing_observation"]


def test_invalid_source_combinations_are_rejected(engine, seeded) -> None:
    cases = [
        {"source_type": "communication", "communication_version_id": None},
        {"source_type": "viewing_observation", "viewing_observation_id": None},
        {
            "source_type": "communication",
            "viewing_observation_id": None,
            "communication_version_id": None,
        },
        {
            "source_type": "viewing_observation",
            "viewing_observation_id": seeded["observation_id"],
            "communication_version_id": seeded["version_id"],
        },
        {"source_type": "other"},
    ]
    for overrides in cases:
        with pytest.raises(IntegrityError):
            _insert_claim(engine, _claim_values(seeded, **overrides))


def test_content_hash_is_required_and_unique_within_a_job(engine, seeded) -> None:
    first = _claim_values(seeded, dedupe_key="same-alignment-key")
    with pytest.raises(IntegrityError):
        _insert_claim(engine, _claim_values(seeded, content_hash=None))
    _insert_claim(engine, first)
    with pytest.raises(IntegrityError):
        _insert_claim(engine, _claim_values(seeded, content_hash=first["content_hash"]))
    # Different jobs may keep the same content and the same alignment key.
    _insert_claim(
        engine,
        _claim_values(
            seeded,
            agent_job_id=seeded["comm_job_2_id"],
            content_hash=first["content_hash"],
            dedupe_key="same-alignment-key",
        ),
    )
    # Viewing rounds have their own partial unique index.
    first_view = _claim_values(
        seeded,
        source_type="viewing_observation",
        communication_version_id=None,
        viewing_observation_id=seeded["observation_id"],
        agent_job_id=seeded["view_job_id"],
    )
    _insert_claim(engine, first_view)
    with pytest.raises(IntegrityError):
        _insert_claim(
            engine,
            _claim_values(
                seeded,
                source_type="viewing_observation",
                communication_version_id=None,
                viewing_observation_id=seeded["observation_id"],
                agent_job_id=seeded["view_job_id"],
                content_hash=first_view["content_hash"],
            ),
        )


def test_disposition_and_confidence_checks(engine, seeded) -> None:
    with pytest.raises(IntegrityError):
        _insert_claim(engine, _claim_values(seeded, disposition="archived"))
    with pytest.raises(IntegrityError):
        _insert_claim(
            engine,
            _claim_values(seeded, disposition="kept", resulting_item_id=seeded["item_id"]),
        )
    with pytest.raises(IntegrityError):
        _insert_claim(
            engine,
            _claim_values(
                seeded,
                disposition="kept",
                disposed_by=seeded["user_id"],
            ),
        )
    with pytest.raises(IntegrityError):
        _insert_claim(engine, _claim_values(seeded, confidence=1.5))


def test_source_assertion_origin_link_and_claim_delete_is_restricted(engine, seeded) -> None:
    claim = _claim_values(seeded)
    _insert_claim(engine, claim)
    assertion_id = uuid.uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO source_assertions "
                "(id, item_id, source_type, communication_version_id, excerpt, asserted_by, "
                "origin_claim_id) VALUES (:id, :iid, 'communication', :vid, '原文摘录', :uid, :cid)"
            ),
            {
                "id": assertion_id,
                "iid": seeded["item_id"],
                "vid": seeded["version_id"],
                "uid": seeded["user_id"],
                "cid": claim["id"],
            },
        )
    with engine.connect() as connection:
        linked = connection.execute(
            text("SELECT origin_claim_id FROM source_assertions WHERE id = :id"),
            {"id": assertion_id},
        ).scalar_one()
    assert linked == claim["id"]
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM extracted_claims WHERE id = :id"), {"id": claim["id"]}
            )
    # Manual assertions remain valid with no claim link.
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO source_assertions "
                "(id, item_id, source_type, excerpt, asserted_by) "
                "VALUES (:id, :iid, 'manual', NULL, :uid)"
            ),
            {"id": uuid.uuid4(), "iid": seeded["item_id"], "uid": seeded["user_id"]},
        )


def test_job_and_observation_deletes_are_restricted(engine, seeded) -> None:
    comm = _claim_values(seeded)
    _insert_claim(engine, comm)
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM agent_jobs WHERE id = :id"), {"id": seeded["comm_job_id"]})

    view = _claim_values(
        seeded,
        source_type="viewing_observation",
        communication_version_id=None,
        viewing_observation_id=seeded["observation_id"],
        agent_job_id=seeded["view_job_id"],
    )
    _insert_claim(engine, view)
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM viewing_observations WHERE id = :id"),
                {"id": seeded["observation_id"]},
            )


# --- M07-B persistence and current-round tests ---------------------------------


def _claimed(
    seeded,
    job_id: uuid.UUID,
    task_type: str,
    target_type: str,
    target_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None = None,
) -> ClaimedJob:
    now = datetime.now(timezone.utc)
    return ClaimedJob(
        id=job_id,
        user_id=user_id or seeded["user_id"],
        task_type=task_type,
        target_type=target_type,
        target_id=target_id,
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="worker-m07b",
        lease_expires_at=now + timedelta(minutes=5),
        started_at=now,
        enqueue_key=f"m07b-{uuid.uuid4().hex}",
    )


def _claim(
    source_observation_id: uuid.UUID | None = None,
    content: str = "承诺内容",
    *,
    target_item_code: str | None = None,
    target_item_name: str | None = None,
    condition_label: str | None = None,
) -> Claim:
    return Claim(
        claim_type="commitment",
        content=content,
        excerpt="原文摘录",
        locator=CandidateLocator(),
        relation_to_existing="new",
        confidence=0.5,
        uncertainty_note="",
        source_observation_id=source_observation_id,
        target_item_code=target_item_code,
        target_item_name=target_item_name,
        condition_label=condition_label,
    )


def _communication_job(seeded) -> ClaimedJob:
    return _claimed(
        seeded,
        seeded["comm_job_id"],
        "extract_commitments",
        "communication_version",
        seeded["version_id"],
    )


def _viewing_job(seeded) -> ClaimedJob:
    return _claimed(
        seeded,
        seeded["view_job_id"],
        "organize_observation",
        "viewing_record",
        seeded["viewing_id"],
    )


def _count_claims(engine) -> int:
    with engine.connect() as connection:
        return int(connection.execute(text("SELECT count(*) FROM extracted_claims")).scalar_one())


def test_persist_target_hints_and_read_them_through_claim_query(engine, seeded) -> None:
    claim = _claim(
        target_item_code="rent_monthly",
        target_item_name="月租金",
        condition_label="整租",
    )
    source = ClaimSource(
        source_type="communication",
        property_id=seeded["property_id"],
        source_id=seeded["communication_id"],
        current_version_id=seeded["version_id"],
    )
    with Session(engine) as db:
        current_job = ClaimQuery.current_job(db, source)
    assert current_job is not None
    job = _claimed(
        seeded,
        current_job.id,
        "extract_commitments",
        "communication_version",
        seeded["version_id"],
    )
    with Session(engine) as db:
        result = persist_from_job(db, job, Claims(claims=[claim]))
        db.commit()
    assert result.created == 1
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT target_item_code, target_item_name, condition_label "
                "FROM extracted_claims WHERE property_id = :pid"
            ),
            {"pid": seeded["property_id"]},
        ).mappings().one()
    assert row == {
        "target_item_code": "rent_monthly",
        "target_item_name": "月租金",
        "condition_label": "整租",
    }
    with Session(engine) as db:
        rows = ClaimQuery.current_claims(db, source)
    assert len(rows) == 1
    assert rows[0].target_item_code == "rent_monthly"
    assert rows[0].target_item_name == "月租金"
    assert rows[0].condition_label == "整租"


def test_persist_communication_claim_uses_version_and_job(engine, seeded) -> None:
    with Session(engine) as db:
        result = persist_from_job(db, _communication_job(seeded), Claims(claims=[_claim()]))
        db.commit()
    assert result.created == 1 and result.skipped == 0
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT property_id, source_type, communication_version_id, "
                "viewing_observation_id, agent_job_id, disposition, content_hash "
                "FROM extracted_claims"
            )
        ).mappings().one()
    assert row["property_id"] == seeded["property_id"]
    assert row["source_type"] == "communication"
    assert row["communication_version_id"] == seeded["version_id"]
    assert row["viewing_observation_id"] is None
    assert row["agent_job_id"] == seeded["comm_job_id"]
    assert row["disposition"] == "pending"
    assert len(row["content_hash"]) == 64


def test_persist_viewing_claim_uses_trusted_observation(engine, seeded) -> None:
    with Session(engine) as db:
        result = persist_from_job(
            db,
            _viewing_job(seeded),
            Claims(claims=[_claim(seeded["observation_id"])]),
        )
        db.commit()
    assert result.created == 1 and result.skipped == 0
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT source_type, communication_version_id, viewing_observation_id, "
                "agent_job_id FROM extracted_claims"
            )
        ).mappings().one()
    assert row["source_type"] == "viewing_observation"
    assert row["communication_version_id"] is None
    assert row["viewing_observation_id"] == seeded["observation_id"]
    assert row["agent_job_id"] == seeded["view_job_id"]


def test_persist_rejects_missing_or_unknown_observation_without_rows(engine, seeded) -> None:
    for observation_id in (None, uuid.uuid4()):
        with Session(engine) as db:
            with pytest.raises(AppError) as error:
                persist_from_job(
                    db,
                    _viewing_job(seeded),
                    Claims(claims=[_claim(observation_id)]),
                )
            assert error.value.code == "VALIDATION_FAILED"
            db.rollback()
    assert _count_claims(engine) == 0


def test_persist_rejects_job_and_payload_mismatch(engine, seeded) -> None:
    wrong_job = _claimed(
        seeded,
        seeded["comm_job_id"],
        "extract_commitments",
        "communication_version",
        uuid.uuid4(),
    )
    with Session(engine) as db:
        with pytest.raises(AppError):
            persist_from_job(db, wrong_job, Claims(claims=[_claim()]))

    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE agent_jobs SET payload = CAST(:payload AS jsonb) WHERE id = :id"
            ),
            {
                "payload": '{"communication_version_id": "%s"}' % uuid.uuid4(),
                "id": seeded["comm_job_id"],
            },
        )
    with Session(engine) as db:
        with pytest.raises(AppError) as error:
            persist_from_job(db, _communication_job(seeded), Claims(claims=[_claim()]))
        assert error.value.code == "VALIDATION_FAILED"
    assert _count_claims(engine) == 0


def test_persist_rejects_cross_user_job(engine, seeded) -> None:
    stranger = _claimed(
        seeded,
        seeded["comm_job_id"],
        "extract_commitments",
        "communication_version",
        seeded["version_id"],
        user_id=uuid.uuid4(),
    )
    with Session(engine) as db:
        with pytest.raises(AppError):
            persist_from_job(db, stranger, Claims(claims=[_claim()]))
    assert _count_claims(engine) == 0


def test_same_job_is_idempotent_and_different_jobs_keep_both_rounds(engine, seeded) -> None:
    output = Claims(claims=[_claim()])
    with Session(engine) as db:
        first = persist_from_job(db, _communication_job(seeded), output)
        db.commit()
    with Session(engine) as db:
        repeat = persist_from_job(db, _communication_job(seeded), output)
        db.commit()
    assert first.created == 1 and repeat.created == 0 and repeat.skipped == 1

    second_job = _claimed(
        seeded,
        seeded["comm_job_2_id"],
        "extract_commitments",
        "communication_version",
        seeded["version_id"],
    )
    with Session(engine) as db:
        other = persist_from_job(db, second_job, output)
        db.commit()
    assert other.created == 1
    with engine.connect() as connection:
        jobs = connection.execute(
            text("SELECT agent_job_id FROM extracted_claims ORDER BY created_at, id")
        ).scalars().all()
    assert set(jobs) == {seeded["comm_job_id"], seeded["comm_job_2_id"]}


def test_callback_rollback_leaves_no_claim(engine, seeded) -> None:
    db = Session(engine)
    try:
        persist_from_job(db, _communication_job(seeded), Claims(claims=[_claim()]))
        assert _count_claims(engine) == 0
        db.rollback()
    finally:
        db.close()
    assert _count_claims(engine) == 0


def test_current_round_ignores_failed_job_and_keeps_history(engine, seeded) -> None:
    output = Claims(claims=[_claim()])
    with Session(engine) as db:
        persist_from_job(db, _communication_job(seeded), output)
        db.commit()
    failed_job = _claimed(
        seeded,
        seeded["comm_job_2_id"],
        "extract_commitments",
        "communication_version",
        seeded["version_id"],
    )
    with Session(engine) as db:
        persist_from_job(db, failed_job, output)
        db.commit()
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE agent_jobs SET status = 'failed', finished_at = now() WHERE id = :id"),
            {"id": seeded["comm_job_2_id"]},
        )

    source = ClaimSource(
        source_type="communication",
        property_id=seeded["property_id"],
        source_id=seeded["communication_id"],
        current_version_id=seeded["version_id"],
    )
    with Session(engine) as db:
        current_job = ClaimQuery.current_job(db, source)
        current_claims = ClaimQuery.current_claims(db, source)
    assert current_job is not None and current_job.id == seeded["comm_job_id"]
    assert [row.agent_job_id for row in current_claims] == [seeded["comm_job_id"]]
    assert _count_claims(engine) == 2


def _queue_claim_job(
    engine,
    seeded,
    *,
    task_type: str,
    target_type: str,
    target_id: uuid.UUID,
    payload: str,
) -> uuid.UUID:
    job_id = uuid.uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO agent_jobs "
                "(id, user_id, plan_id, task_type, target_type, target_id, status, payload, enqueue_key, "
                "authorized_at, authorized_by, authorization_fingerprint, authorization_generation) "
                "VALUES (:id, :uid, :plan, :task, :target_type, :target_id, 'queued', "
                "CAST(:payload AS jsonb), :key, now(), :uid, :fingerprint, :generation)"
            ),
            {
                "id": job_id,
                "uid": seeded["user_id"],
                "plan": seeded["plan_id"],
                "task": task_type,
                "target_type": target_type,
                "target_id": target_id,
                "payload": payload,
                "key": f"m07b-worker-{uuid.uuid4().hex}",
                "fingerprint": TEST_FINGERPRINT,
                "generation": TEST_GENERATION,
            },
        )
    return job_id


def _worker_claim(
    excerpt: str,
    *,
    target_item_code: str | None = None,
    target_item_name: str | None = None,
    condition_label: str | None = None,
) -> dict[str, object]:
    claim: dict[str, object] = {
        "claim_type": "commitment",
        "content": "待确认承诺",
        "excerpt": excerpt,
        "locator": {},
        "relation_to_existing": "new",
        "confidence": 0.5,
        "uncertainty_note": "",
    }
    if target_item_code is not None:
        claim["target_item_code"] = target_item_code
    if target_item_name is not None:
        claim["target_item_name"] = target_item_name
    if condition_label is not None:
        claim["condition_label"] = condition_label
    return claim


def _worker_gateway(claim: dict[str, object]) -> AgentGateway:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate_test",
        llm_enabled=True,
        llm_api_key="test-key",
        llm_model="fake",
    )
    return AgentGateway(settings, FakeMaterialModel([{"claims": [claim]}]))  # type: ignore[arg-type]


def test_production_loop_persists_communication_claim(engine, seeded) -> None:
    job_id = _queue_claim_job(
        engine,
        seeded,
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=seeded["version_id"],
        payload='{"communication_version_id": "%s"}' % seeded["version_id"],
    )
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    register_extract_commitments_handler(
        M06CommunicationSource(factory),
        _worker_gateway(_worker_claim("沟通原文")),
    )
    expected_job = job_id
    now = datetime.now(timezone.utc)
    status = run_claim_iteration(
        factory,
        "worker-m07b",
        now,
        callback=persist_from_job,
        clock=lambda: now,
        authorized_user_id=seeded["user_id"],
        authorization_generation=TEST_GENERATION,
    )
    assert status is not None and status.outcome == "succeeded"
    with Session(engine) as db:
        claim = db.execute(
            text(
                "SELECT source_type, communication_version_id, viewing_observation_id, "
                "agent_job_id FROM extracted_claims"
            )
        ).mappings().one()
        job_status = db.execute(
            text("SELECT status FROM agent_jobs WHERE id = :id"), {"id": expected_job}
        ).scalar_one()
    assert claim["source_type"] == "communication"
    assert claim["communication_version_id"] == seeded["version_id"]
    assert claim["viewing_observation_id"] is None
    assert claim["agent_job_id"] == expected_job
    assert job_status == "succeeded"


def test_production_loop_persists_alignment_hints(engine, seeded) -> None:
    job_id = _queue_claim_job(
        engine,
        seeded,
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=seeded["version_id"],
        payload='{"communication_version_id": "%s"}' % seeded["version_id"],
    )
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    register_extract_commitments_handler(
        M06CommunicationSource(factory),
        _worker_gateway(
            _worker_claim(
                "沟通原文",
                target_item_code="rent_monthly",
                target_item_name="月租金",
                condition_label="整租",
            )
        ),
    )
    now = datetime.now(timezone.utc)
    status = run_claim_iteration(
        factory,
        "worker-m07b",
        now,
        callback=persist_from_job,
        clock=lambda: now,
        authorized_user_id=seeded["user_id"],
        authorization_generation=TEST_GENERATION,
    )
    assert status is not None and status.outcome == "succeeded"
    with Session(engine) as db:
        row = db.execute(
            text(
                "SELECT target_item_code, target_item_name, condition_label "
                "FROM extracted_claims WHERE agent_job_id = :jid"
            ),
            {"jid": job_id},
        ).mappings().one()
    assert row == {
        "target_item_code": "rent_monthly",
        "target_item_name": "月租金",
        "condition_label": "整租",
    }


def test_production_loop_persists_viewing_claim_with_observation(engine, seeded) -> None:
    job_id = _queue_claim_job(
        engine,
        seeded,
        task_type="organize_observation",
        target_type="viewing_record",
        target_id=seeded["viewing_id"],
        payload="{}",
    )
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    register_organize_observation_handler(
        factory,
        _worker_gateway(_worker_claim("观察原文")),
    )
    expected_job = job_id
    now = datetime.now(timezone.utc)
    status = run_claim_iteration(
        factory,
        "worker-m07b",
        now,
        callback=persist_from_job,
        clock=lambda: now,
        authorized_user_id=seeded["user_id"],
        authorization_generation=TEST_GENERATION,
    )
    assert status is not None and status.outcome == "succeeded"
    with Session(engine) as db:
        claim = db.execute(
            text(
                "SELECT source_type, communication_version_id, viewing_observation_id, "
                "agent_job_id FROM extracted_claims"
            )
        ).mappings().one()
        job_status = db.execute(
            text("SELECT status FROM agent_jobs WHERE id = :id"), {"id": expected_job}
        ).scalar_one()
    assert claim["source_type"] == "viewing_observation"
    assert claim["communication_version_id"] is None
    assert claim["viewing_observation_id"] == seeded["observation_id"]
    assert claim["agent_job_id"] == expected_job
    assert job_status == "succeeded"


def test_production_callback_exception_rolls_back_claim_and_job(engine, seeded) -> None:
    job_id = _queue_claim_job(
        engine,
        seeded,
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=seeded["version_id"],
        payload='{"communication_version_id": "%s"}' % seeded["version_id"],
    )
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    register_extract_commitments_handler(
        M06CommunicationSource(factory),
        _worker_gateway(_worker_claim("沟通原文")),
    )

    def failing_callback(db, job, output) -> None:
        persist_from_job(db, job, output)
        raise RuntimeError("stop")

    now = datetime.now(timezone.utc)
    status = run_claim_iteration(
        factory,
        "worker-m07b",
        now,
        callback=failing_callback,
        clock=lambda: now,
        authorized_user_id=seeded["user_id"],
        authorization_generation=TEST_GENERATION,
    )
    assert status is not None and status.outcome == "failed"
    with Session(engine) as db:
        claims = db.execute(text("SELECT count(*) FROM extracted_claims")).scalar_one()
        row = db.execute(
            text("SELECT status, error_code FROM agent_jobs WHERE id = :id"),
            {"id": job_id},
        ).mappings().one()
    assert claims == 0
    assert row["status"] == "queued"
    assert row["error_code"] == "handler_error"
