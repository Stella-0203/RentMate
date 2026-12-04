"""M07 property-wide available-Claim query on the real test schema."""

import hashlib
import os
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import import_all_models
from app.db.session import create_db_engine
from app.modules.archive.item_models import InformationItem, SourceAssertion
from app.modules.archive.item_schemas import ItemCreate
from app.modules.archive.items_service import confirm_item, create_manual_item, exclude_item
from app.modules.extraction.models import ExtractedClaim
from app.modules.extraction.queries import ClaimQuery
from app.modules.extraction.schemas import (
    AvailableClaimView,
    ClaimEligibilityView,
    ClaimView,
)
from app.modules.identity.schemas import CurrentUser
from app.modules.issue.models import Issue
from app.shared.errors import AppError

import_all_models()

_PREFIX = "m07-available-"


@pytest.fixture
def env() -> Iterator[tuple[Session, CurrentUser, dict[str, uuid.UUID]]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = factory()
    ids = {
        name: uuid.uuid4()
        for name in (
            "user",
            "plan",
            "property",
            "foreign_user",
            "foreign_plan",
            "foreign_property",
            "comm",
            "comm_v1",
            "comm_v2",
            "comm_v1_job",
            "comm_v2_job",
            "comm_v2_queued_job",
            "queued_comm",
            "queued_v1",
            "queued_job",
            "viewing",
            "observation",
            "view_job",
        )
    }
    try:
        _seed(session, ids)
        user = CurrentUser(
            id=ids["user"],
            email=f"{_PREFIX}{ids['user']}@example.com",
            display_name="M07 Available",
            role="user",
            created_at=datetime.now(timezone.utc),
        )
        yield session, user, ids
    finally:
        session.rollback()
        session.close()
        engine.dispose()


def _seed(session: Session, ids: dict[str, uuid.UUID]) -> None:
    session.execute(
        text(
            "INSERT INTO users (id,email,password_hash,display_name,role,status) "
            "VALUES (:id,:email,'test-only-not-a-real-hash','M07 Available','user','active')"
        ),
        {"id": ids["user"], "email": f"{_PREFIX}{ids['user']}@example.com"},
    )
    session.execute(
        text(
            "INSERT INTO users (id,email,password_hash,display_name,role,status) "
            "VALUES (:id,:email,'test-only-not-a-real-hash','M07 Foreign','user','active')"
        ),
        {"id": ids["foreign_user"], "email": f"{_PREFIX}{ids['foreign_user']}@example.com"},
    )
    session.execute(
        text("INSERT INTO rental_plans (id,user_id,name) VALUES (:id,:uid,'m07-available')"),
        {"id": ids["plan"], "uid": ids["user"]},
    )
    session.execute(
        text("INSERT INTO rental_plans (id,user_id,name) VALUES (:id,:uid,'m07-foreign')"),
        {"id": ids["foreign_plan"], "uid": ids["foreign_user"]},
    )
    session.execute(
        text("INSERT INTO properties (id,plan_id,name) VALUES (:id,:pid,'m07-available')"),
        {"id": ids["property"], "pid": ids["plan"]},
    )
    session.execute(
        text("INSERT INTO properties (id,plan_id,name) VALUES (:id,:pid,'m07-foreign')"),
        {"id": ids["foreign_property"], "pid": ids["foreign_plan"]},
    )

    session.execute(
        text(
            "INSERT INTO communication_records (id,property_id,occurred_at,current_version_no) "
            "VALUES (:id,:pid,now(),2)"
        ),
        {"id": ids["comm"], "pid": ids["property"]},
    )
    for version_id, version_no in ((ids["comm_v1"], 1), (ids["comm_v2"], 2)):
        session.execute(
            text(
                "INSERT INTO communication_versions "
                "(id,record_id,version_no,content,change_type,created_by) "
                "VALUES (:id,:rid,:no,'沟通原文','create',:uid)"
            ),
            {
                "id": version_id,
                "rid": ids["comm"],
                "no": version_no,
                "uid": ids["user"],
            },
        )
    session.execute(
        text(
            "INSERT INTO communication_records (id,property_id,occurred_at,current_version_no) "
            "VALUES (:id,:pid,now(),1)"
        ),
        {"id": ids["queued_comm"], "pid": ids["property"]},
    )
    session.execute(
        text(
            "INSERT INTO communication_versions "
            "(id,record_id,version_no,content,change_type,created_by) "
            "VALUES (:id,:rid,1,'排队原文','create',:uid)"
        ),
        {"id": ids["queued_v1"], "rid": ids["queued_comm"], "uid": ids["user"]},
    )

    session.execute(
        text(
            "INSERT INTO viewing_records (id,property_id,viewed_at,checklist) "
            "VALUES (:id,:pid,now(),'[]'::jsonb)"
        ),
        {"id": ids["viewing"], "pid": ids["property"]},
    )
    session.execute(
        text(
            "INSERT INTO viewing_observations (id,viewing_record_id,content,observed_at) "
            "VALUES (:id,:vid,'观察原文',now())"
        ),
        {"id": ids["observation"], "vid": ids["viewing"]},
    )

    _job(
        session,
        ids,
        "comm_v1_job",
        "extract_commitments",
        "communication_version",
        ids["comm_v1"],
        "succeeded",
        "m07-available-comm-v1",
        finished=True,
    )
    _job(
        session,
        ids,
        "comm_v2_job",
        "extract_commitments",
        "communication_version",
        ids["comm_v2"],
        "succeeded",
        "m07-available-comm-v2",
        finished=True,
    )
    _job(
        session,
        ids,
        "comm_v2_queued_job",
        "extract_commitments",
        "communication_version",
        ids["comm_v2"],
        "queued",
        "m07-available-comm-v2-queued",
        finished=False,
    )
    _job(
        session,
        ids,
        "queued_job",
        "extract_commitments",
        "communication_version",
        ids["queued_v1"],
        "queued",
        "m07-available-queued",
        finished=False,
    )
    _job(
        session,
        ids,
        "view_job",
        "organize_observation",
        "viewing_record",
        ids["viewing"],
        "succeeded",
        "m07-available-view",
        finished=True,
    )

    issue = Issue(
        property_id=ids["property"],
        title="核对问题",
        description=None,
        status="tracking",
        origin="claim",
        created_by=ids["user"],
    )
    session.add(issue)
    session.flush()
    ids["issue"] = issue.id


def _job(
    session: Session,
    ids: dict[str, uuid.UUID],
    key: str,
    task_type: str,
    target_type: str,
    target_id: uuid.UUID,
    status: str,
    enqueue_key: str,
    *,
    finished: bool,
) -> None:
    session.execute(
        text(
            "INSERT INTO agent_jobs "
            "(id,user_id,plan_id,task_type,target_type,target_id,status,payload,enqueue_key,finished_at) "
            "VALUES (:id,:uid,:plan,:task,:target_type,:target_id,:status,'{}'::jsonb,:key,"
            "CASE WHEN :finished THEN now() ELSE NULL END)"
        ),
        {
            "id": ids[key],
            "uid": ids["user"],
            "plan": ids["plan"],
            "task": task_type,
            "target_type": target_type,
            "target_id": target_id,
            "status": status,
            "key": enqueue_key,
            "finished": finished,
        },
    )


def _item(
    session: Session,
    user: CurrentUser,
    ids: dict[str, uuid.UUID],
    *,
    status: str,
) -> tuple[InformationItem, uuid.UUID]:
    dto = create_manual_item(
        session,
        user,
        ids["property"],
        ItemCreate(
            name=f"租金-{status}-{uuid.uuid4().hex[:6]}",
            category="cost",
            nature="fact",
            value_type="text",
            value_text="4500",
        ),
    )
    item = session.get(InformationItem, dto.id)
    assert item is not None
    if status in {"confirmed", "recheck", "excluded"}:
        confirm_item(session, user, item.id, item.version, None)
        session.refresh(item)
    if status == "recheck":
        session.execute(
            text("UPDATE information_items SET confirm_status='recheck' WHERE id=:id"),
            {"id": item.id},
        )
        session.refresh(item)
    if status == "excluded":
        exclude_item(session, user, item.id, item.version)
        session.refresh(item)
    assertion_id = session.scalar(
        select(SourceAssertion.id)
        .where(SourceAssertion.item_id == item.id)
        .order_by(SourceAssertion.created_at.asc(), SourceAssertion.id.asc())
        .limit(1)
    )
    assert assertion_id is not None
    return item, assertion_id


def _claim(
    session: Session,
    ids: dict[str, uuid.UUID],
    *,
    job: str,
    source_type: str = "communication",
    version: str = "comm_v2",
    observation: str = "observation",
    disposition: str = "kept",
    claim_type: str = "commitment",
    item: InformationItem | None = None,
    assertion_id: uuid.UUID | None = None,
    created_at: datetime | None = None,
    target_item_code: str | None = None,
    target_item_name: str | None = None,
    condition_label: str | None = None,
) -> ExtractedClaim:
    moment = created_at or datetime.now(timezone.utc)
    row = ExtractedClaim(
        property_id=ids["property"],
        source_type=source_type,
        communication_version_id=ids[version] if source_type == "communication" else None,
        viewing_observation_id=ids[observation]
        if source_type == "viewing_observation"
        else None,
        claim_type=claim_type,
        content=f"内容-{uuid.uuid4().hex[:8]}",
        excerpt=f"摘录-{uuid.uuid4().hex[:8]}",
        target_item_code=target_item_code,
        target_item_name=target_item_name,
        condition_label=condition_label,
        disposition=disposition,
        resulting_item_id=item.id if disposition == "archived" else None,
        resulting_assertion_id=assertion_id if disposition == "archived" else None,
        resulting_issue_id=ids["issue"]
        if disposition in {"issue_created", "issue_linked"}
        else None,
        disposed_by=ids["user"] if disposition != "pending" else None,
        disposed_at=moment if disposition != "pending" else None,
        agent_job_id=ids[job],
        content_hash=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
        created_at=moment,
        updated_at=moment,
    )
    session.add(row)
    session.flush()
    return row


def _seed_claims(
    session: Session,
    user: CurrentUser,
    ids: dict[str, uuid.UUID],
) -> dict[str, uuid.UUID]:
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    claims = {}
    claims["historical"] = _claim(
        session,
        ids,
        job="comm_v1_job",
        version="comm_v1",
        created_at=base,
    ).id
    claims["current"] = _claim(
        session,
        ids,
        job="comm_v2_job",
        created_at=base + timedelta(seconds=1),
        target_item_code="rent_monthly",
        target_item_name="月租金",
        condition_label="朝南",
    ).id
    claims["current_queued"] = _claim(
        session,
        ids,
        job="comm_v2_queued_job",
        created_at=base + timedelta(seconds=2),
    ).id
    claims["queued_only"] = _claim(
        session,
        ids,
        job="queued_job",
        version="queued_v1",
        created_at=base + timedelta(seconds=3),
    ).id

    claims["kept_condition"] = _claim(
        session,
        ids,
        job="comm_v2_job",
        disposition="kept",
        claim_type="condition",
        created_at=base + timedelta(seconds=4),
    ).id
    claims["kept_open_question"] = _claim(
        session,
        ids,
        job="comm_v2_job",
        disposition="kept",
        claim_type="open_question",
        created_at=base + timedelta(seconds=5),
    ).id
    claims["issue_created"] = _claim(
        session,
        ids,
        job="comm_v2_job",
        disposition="issue_created",
        created_at=base + timedelta(seconds=6),
    ).id
    claims["issue_linked"] = _claim(
        session,
        ids,
        job="comm_v2_job",
        disposition="issue_linked",
        created_at=base + timedelta(seconds=7),
    ).id
    claims["ignored"] = _claim(
        session,
        ids,
        job="comm_v2_job",
        disposition="ignored",
        created_at=base + timedelta(seconds=8),
    ).id
    claims["pending"] = _claim(
        session,
        ids,
        job="comm_v2_job",
        disposition="pending",
        created_at=base + timedelta(seconds=9),
    ).id

    for status in ("confirmed", "pending", "recheck", "excluded"):
        item, assertion_id = _item(session, user, ids, status=status)
        claims[f"archived_{status}"] = _claim(
            session,
            ids,
            job="comm_v2_job",
            disposition="archived",
            item=item,
            assertion_id=assertion_id,
            created_at=base + timedelta(seconds=10 + len(claims)),
        ).id

    claims["viewing"] = _claim(
        session,
        ids,
        job="view_job",
        source_type="viewing_observation",
        created_at=base + timedelta(seconds=30),
    ).id
    return claims


def test_current_round_only_and_historical_isolation(env) -> None:
    session, user, ids = env
    claims = _seed_claims(session, user, ids)

    rows = ClaimQuery.list_available(session, user, ids["property"])
    returned = {row.claim.id for row in rows}

    assert claims["current"] in returned
    assert claims["historical"] not in returned
    assert claims["current_queued"] not in returned
    assert claims["queued_only"] not in returned
    current = next(row for row in rows if row.claim.id == claims["current"])
    assert current.claim.current_round is True
    assert current.claim.agent_job_id == ids["comm_v2_job"]
    assert current.claim.source_id == ids["comm_v2"]


def test_multi_source_and_target_hints(env) -> None:
    session, user, ids = env
    claims = _seed_claims(session, user, ids)

    rows = ClaimQuery.list_available(session, user, ids["property"])
    by_id = {row.claim.id: row for row in rows}

    assert claims["current"] in by_id
    assert claims["viewing"] in by_id
    current = by_id[claims["current"]]
    assert current.claim.target_item_code == "rent_monthly"
    assert current.claim.target_item_name == "月租金"
    assert current.claim.condition_label == "朝南"
    assert by_id[claims["viewing"]].claim.source_kind == "viewing_observation"


def test_d100_roles_and_non_participating_claims(env) -> None:
    session, user, ids = env
    claims = _seed_claims(session, user, ids)

    rows = ClaimQuery.list_available(session, user, ids["property"])
    by_id = {row.claim.id: row for row in rows}

    assert by_id[claims["current"]].eligibility.participation == "communication_claim"
    assert by_id[claims["current"]].eligibility.reason == "kept_commitment"
    assert by_id[claims["archived_confirmed"]].eligibility.participation == "archive"
    assert by_id[claims["archived_confirmed"]].eligibility.reason == "item_confirmed"

    for key in (
        "kept_condition",
        "kept_open_question",
        "issue_created",
        "issue_linked",
        "ignored",
        "pending",
        "archived_pending",
        "archived_recheck",
        "archived_excluded",
    ):
        assert claims[key] not in by_id, key


def test_available_claim_view_serialization(env) -> None:
    session, user, ids = env
    claims = _seed_claims(session, user, ids)
    rows = ClaimQuery.list_available(session, user, ids["property"])
    current = next(row for row in rows if row.claim.id == claims["current"])

    payload = current.model_dump(mode="json")
    assert set(payload) == {"claim", "eligibility"}
    assert set(payload["claim"]) == set(ClaimView.model_fields)
    assert set(payload["eligibility"]) == set(ClaimEligibilityView.model_fields)
    assert payload["claim"]["id"] == str(claims["current"])
    assert payload["eligibility"]["participation"] == "communication_claim"


def test_query_sorted_by_created_at(env) -> None:
    session, user, ids = env
    claims = _seed_claims(session, user, ids)

    rows = ClaimQuery.list_available(session, user, ids["property"])
    ordered = [row.claim.id for row in rows]
    expected = [
        claims["current"],
        claims["archived_confirmed"],
        claims["viewing"],
    ]
    assert [claim_id for claim_id in ordered if claim_id in expected] == expected


def test_property_ownership_and_missing_property(env) -> None:
    session, user, ids = env
    _seed_claims(session, user, ids)

    with pytest.raises(AppError) as foreign:
        ClaimQuery.list_available(session, user, ids["foreign_property"])
    assert foreign.value.code == "OVERREACH"

    with pytest.raises(AppError) as missing:
        ClaimQuery.list_available(session, user, uuid.uuid4())
    assert missing.value.code == "OVERREACH"


def test_all_current_claims_for_unowned_property_are_never_returned(env) -> None:
    session, user, ids = env
    _seed_claims(session, user, ids)

    rows = ClaimQuery.list_available(session, user, ids["property"])
    assert all(row.claim.property_id == ids["property"] for row in rows)


def test_only_available_claim_view_is_returned(env) -> None:
    session, user, ids = env
    _seed_claims(session, user, ids)

    rows = ClaimQuery.list_available(session, user, ids["property"])
    assert rows
    assert all(isinstance(row, AvailableClaimView) for row in rows)
    assert all(row.eligibility.participation in {"archive", "communication_claim"} for row in rows)
    assert all(row.claim.available_for_verification is True for row in rows)


def test_empty_property_returns_empty_list(env) -> None:
    session, user, ids = env
    empty_property = uuid.uuid4()
    session.execute(
        text("INSERT INTO properties (id,plan_id,name) VALUES (:id,:pid,'empty')"),
        {"id": empty_property, "pid": ids["plan"]},
    )
    session.flush()

    assert ClaimQuery.list_available(session, user, empty_property) == []
