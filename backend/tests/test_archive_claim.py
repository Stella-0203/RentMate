"""M04 archiveClaim service tests on the real archive/claim schema."""

import hashlib
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import import_all_models
from app.db.session import create_db_engine
from app.modules.archive.item_models import (
    DifferenceRecord,
    InformationItem,
    SourceAssertion,
)
from app.modules.archive.item_schemas import (
    ArchiveClaimInput,
    ArchiveClaimValue,
    ArchiveNewItem,
    ItemCreate,
)
from app.modules.archive.items_service import archive_claim, confirm_item, create_manual_item
from app.modules.extraction.models import ExtractedClaim
from app.modules.identity.schemas import CurrentUser
from app.shared.errors import AppError

import_all_models()

_PREFIX = "m07c-"


@pytest.fixture
def env():
    engine = create_db_engine(os.environ["DATABASE_URL"])
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = factory()
    stale = session.execute(
        text(
            "SELECT p.id, r.id, u.id FROM properties p "
            "JOIN rental_plans r ON r.id = p.plan_id "
            "JOIN users u ON u.id = r.user_id "
            "WHERE u.email LIKE :prefix"
        ),
        {"prefix": f"{_PREFIX}%"},
    ).all()
    for property_id, plan_id, user_id in stale:
        _purge(session, {"property": property_id, "plan": plan_id, "user": user_id})
    session.rollback()
    ids = {name: uuid.uuid4() for name in (
        "user", "plan", "property", "communication", "version", "viewing", "observation"
    )}
    with session.begin():
        session.execute(
            text(
                "INSERT INTO users (id,email,password_hash,display_name,role,status) "
                "VALUES (:id,:email,'test-only-not-a-real-hash','M07C Tester','user','active')"
            ),
            {"id": ids["user"], "email": f"{_PREFIX}{ids['user']}@example.com"},
        )
        session.execute(
            text("INSERT INTO rental_plans (id,user_id,name) VALUES (:id,:uid,'m07c-plan')"),
            {"id": ids["plan"], "uid": ids["user"]},
        )
        session.execute(
            text("INSERT INTO properties (id,plan_id,name) VALUES (:id,:pid,'m07c-property')"),
            {"id": ids["property"], "pid": ids["plan"]},
        )
        session.execute(
            text(
                "INSERT INTO communication_records (id,property_id,occurred_at,current_version_no) "
                "VALUES (:id,:pid,now(),1)"
            ),
            {"id": ids["communication"], "pid": ids["property"]},
        )
        session.execute(
            text(
                "INSERT INTO communication_versions "
                "(id,record_id,version_no,content,change_type,created_by) "
                "VALUES (:id,:rid,1,'沟通原文','create',:uid)"
            ),
            {"id": ids["version"], "rid": ids["communication"], "uid": ids["user"]},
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
    user = CurrentUser(
        id=ids["user"],
        email=f"{_PREFIX}{ids['user']}@example.com",
        display_name="M07C Tester",
        role="user",
        created_at=datetime.now(timezone.utc),
    )
    try:
        yield session, user, ids
    finally:
        _purge(session, ids)
        session.close()
        engine.dispose()


def _purge(session: Session, ids: dict[str, uuid.UUID]) -> None:
    session.rollback()
    property_id = ids["property"]
    with session.begin():
        session.execute(text("SELECT set_config('rentmate.history_maintenance','on',true)"))
        session.execute(
            text(
                "UPDATE information_items "
                "SET baseline_assertion_id = NULL, confirm_status = 'pending' "
                "WHERE property_id = :pid"
            ),
            {"pid": property_id},
        )
        item_filter = "item_id IN (SELECT id FROM information_items WHERE property_id = :pid)"
        session.execute(
            text(f"UPDATE source_assertions SET revision_of = NULL, superseded_by = NULL WHERE {item_filter}"),
            {"pid": property_id},
        )
        session.execute(
            text(f"DELETE FROM difference_record_assertions WHERE {item_filter}"),
            {"pid": property_id},
        )
        session.execute(
            text(f"DELETE FROM information_history WHERE {item_filter}"),
            {"pid": property_id},
        )
        session.execute(
            text(f"DELETE FROM difference_records WHERE {item_filter}"),
            {"pid": property_id},
        )
        session.execute(
            text(f"DELETE FROM source_assertions WHERE {item_filter}"),
            {"pid": property_id},
        )
        session.execute(
            text("DELETE FROM extracted_claims WHERE property_id = :pid"),
            {"pid": property_id},
        )
        session.execute(
            text(
                "DELETE FROM viewing_observations WHERE viewing_record_id IN "
                "(SELECT id FROM viewing_records WHERE property_id = :pid)"
            ),
            {"pid": property_id},
        )
        session.execute(text("DELETE FROM viewing_records WHERE property_id = :pid"), {"pid": property_id})
        session.execute(
            text(
                "DELETE FROM communication_versions WHERE record_id IN "
                "(SELECT id FROM communication_records WHERE property_id = :pid)"
            ),
            {"pid": property_id},
        )
        session.execute(
            text("DELETE FROM communication_records WHERE property_id = :pid"),
            {"pid": property_id},
        )
        session.execute(text("DELETE FROM information_items WHERE property_id = :pid"), {"pid": property_id})
        session.execute(
            text("DELETE FROM properties WHERE id = :pid"),
            {"pid": property_id},
        )
        session.execute(
            text("DELETE FROM rental_plans WHERE id = :plid"),
            {"plid": ids["plan"]},
        )
        session.execute(
            text("DELETE FROM users WHERE id = :uid"),
            {"uid": ids["user"]},
        )


def _claim(
    session: Session,
    ids: dict[str, uuid.UUID],
    *,
    source_type: str = "communication",
    content: str = "承诺内容",
) -> ExtractedClaim:
    row = ExtractedClaim(
        property_id=ids["property"],
        source_type=source_type,
        communication_version_id=ids["version"] if source_type == "communication" else None,
        viewing_observation_id=ids["observation"] if source_type == "viewing_observation" else None,
        claim_type="commitment",
        content=content,
        excerpt="原文摘录",
        disposition="pending",
        content_hash=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
    )
    session.add(row)
    session.flush()
    return row


def _item(
    session: Session,
    user: CurrentUser,
    ids: dict[str, uuid.UUID],
    *,
    value: str = "旧值",
    confirmed: bool = False,
) -> InformationItem:
    dto = create_manual_item(
        session,
        user,
        ids["property"],
        ItemCreate(
            name="月租金",
            category="cost",
            nature="fact",
            value_type="text",
            value_text=value,
        ),
    )
    item = session.get(InformationItem, dto.id)
    assert item is not None
    if confirmed:
        confirm_item(session, user, item.id, item.version, None)
        session.refresh(item)
    return item


def _input(
    session: Session,
    user: CurrentUser,
    ids: dict[str, uuid.UUID],
    claim: ExtractedClaim,
    value: str,
    *,
    item: InformationItem | None = None,
    new_item: ArchiveNewItem | None = None,
    confirm_replace: bool = False,
    expected: int | None = None,
) -> ArchiveClaimInput:
    return ArchiveClaimInput(
        claim_id=claim.id,
        property_id=ids["property"],
        source_type=claim.source_type,
        communication_version_id=claim.communication_version_id,
        viewing_observation_id=claim.viewing_observation_id,
        value=ArchiveClaimValue(value_text=value),
        excerpt=claim.excerpt,
        item_id=item.id if item is not None else None,
        new_item=new_item,
        expected_item_version=expected if expected is not None else (item.version if item is not None else None),
        confirm_replace=confirm_replace,
    )


def test_archive_new_item(env) -> None:
    session, user, ids = env
    claim = _claim(session, ids)
    result = archive_claim(
        session,
        user,
        _input(
            session,
            user,
            ids,
            claim,
            "新值",
            new_item=ArchiveNewItem(
                name="押金",
                category="cost",
                nature="fact",
                value_type="text",
            ),
            expected=99,
        ),
    )
    session.commit()
    assert result.created_item and result.baseline_changed
    assert result.item.confirm_status == "confirmed"
    assertion = session.get(SourceAssertion, result.assertion_id)
    assert assertion is not None and assertion.origin_claim_id == claim.id
    assert assertion.content_text == "新值"


def test_archive_viewing_observation_source(env) -> None:
    session, user, ids = env
    item = _item(session, user, ids, value="旧值", confirmed=False)
    claim = _claim(session, ids, source_type="viewing_observation")
    result = archive_claim(session, user, _input(session, user, ids, claim, "新值", item=item))
    assertion = session.get(SourceAssertion, result.assertion_id)
    assert assertion is not None
    assert assertion.source_type == "viewing_observation"
    assert assertion.viewing_observation_id == ids["observation"]
    assert assertion.communication_version_id is None


def test_archive_rejects_unknown_target_item(env) -> None:
    session, user, ids = env
    claim = _claim(session, ids)
    payload = ArchiveClaimInput(
        claim_id=claim.id,
        property_id=ids["property"],
        source_type="communication",
        communication_version_id=ids["version"],
        claim_type="commitment",
        content=claim.content,
        final_value=ArchiveClaimValue(value_text="新值"),
        excerpt=claim.excerpt,
        target_item_id=uuid.uuid4(),
        expected_item_version=1,
        asserted_by=user.id,
    )
    with pytest.raises(AppError) as error:
        archive_claim(session, user, payload)
    assert error.value.code == "OVERREACH"


def test_archive_pending_item(env) -> None:
    session, user, ids = env
    item = _item(session, user, ids, value="旧值", confirmed=False)
    claim = _claim(session, ids)
    expected_version = item.version
    result = archive_claim(session, user, _input(session, user, ids, claim, "新值", item=item))
    session.commit()
    assert result.baseline_changed and not result.created_item
    session.refresh(item)
    assert item.confirm_status == "confirmed"
    assert item.baseline_value_text == "新值"
    assert item.version == expected_version + 1


def test_archive_confirmed_same_value_keeps_baseline(env) -> None:
    session, user, ids = env
    item = _item(session, user, ids, value="旧值", confirmed=True)
    baseline_id = item.baseline_assertion_id
    version = item.version
    claim = _claim(session, ids)
    result = archive_claim(session, user, _input(session, user, ids, claim, "旧值", item=item))
    session.commit()
    assert not result.baseline_changed
    session.refresh(item)
    assert item.baseline_assertion_id == baseline_id
    assert item.version == version
    assertion = session.get(SourceAssertion, result.assertion_id)
    assert assertion is not None and assertion.origin_claim_id == claim.id
    events = list(
        session.scalars(
            text("SELECT event_type FROM information_history WHERE item_id = :item"),
            {"item": item.id},
        )
    )
    assert "source_revised" in events


def test_archive_confirmed_different_requires_confirmation(env) -> None:
    session, user, ids = env
    item = _item(session, user, ids, value="旧值", confirmed=True)
    before = len(list(session.scalars(text("SELECT id FROM source_assertions"))))
    claim = _claim(session, ids)
    with pytest.raises(AppError) as error:
        archive_claim(session, user, _input(session, user, ids, claim, "新值", item=item))
    assert error.value.code == "STATE_ILLEGAL"
    assert len(list(session.scalars(text("SELECT id FROM source_assertions")))) == before
    session.refresh(item)
    assert item.baseline_value_text == "旧值"


def test_archive_confirmed_different_with_confirmation_replaces_baseline(env) -> None:
    session, user, ids = env
    item = _item(session, user, ids, value="旧值", confirmed=True)
    old_baseline_id = item.baseline_assertion_id
    old_version = item.version
    claim = _claim(session, ids)
    result = archive_claim(
        session,
        user,
        _input(
            session,
            user,
            ids,
            claim,
            "新值",
            item=item,
            confirm_replace=True,
        ),
    )
    session.commit()
    assert result.baseline_changed
    session.refresh(item)
    assert item.baseline_value_text == "新值"
    assert item.version == old_version + 1
    old = session.get(SourceAssertion, old_baseline_id)
    new = session.get(SourceAssertion, result.assertion_id)
    assert old is not None and new is not None
    assert old.superseded_by == new.id
    assert new.origin_claim_id == claim.id
    history_events = list(
        session.scalars(
            text("SELECT event_type FROM information_history WHERE item_id = :item"),
            {"item": item.id},
        )
    )
    assert "modified" in history_events


def test_archive_stale_item_version_is_rejected(env) -> None:
    session, user, ids = env
    item = _item(session, user, ids, value="旧值", confirmed=True)
    claim = _claim(session, ids)
    with pytest.raises(AppError) as error:
        archive_claim(
            session,
            user,
            _input(session, user, ids, claim, "新值", item=item, confirm_replace=True, expected=item.version + 1),
        )
    assert error.value.code == "VERSION_CONFLICT"
    assert error.value.details == {
        "expected_version": item.version + 1,
        "actual_version": item.version,
    }


def test_archive_new_item_rejects_conflicting_units(env) -> None:
    session, user, ids = env
    claim = _claim(session, ids)
    payload = ArchiveClaimInput(
        claim_id=claim.id,
        property_id=ids["property"],
        source_type="communication",
        communication_version_id=ids["version"],
        excerpt=claim.excerpt,
        new_item=ArchiveNewItem(
            name="押金",
            category="cost",
            nature="fact",
            value_type="text",
            unit="元",
        ),
        final_value=ArchiveClaimValue(value_text="4000", value_unit="元/月"),
    )
    with pytest.raises(AppError) as error:
        archive_claim(session, user, payload)
    assert error.value.code == "VALIDATION_FAILED"


def test_archive_rejects_recheck_excluded_and_open_difference(env) -> None:
    session, user, ids = env
    for state in ("recheck", "excluded", "difference"):
        item = _item(session, user, ids, value="旧值", confirmed=True)
        if state == "recheck":
            item.confirm_status = "recheck"
        elif state == "excluded":
            item.confirm_status = "excluded"
            item.status_before_exclusion = "confirmed"
        else:
            session.add(DifferenceRecord(item_id=item.id, status="open"))
        session.flush()
        claim = _claim(session, ids)
        with pytest.raises(AppError) as error:
            archive_claim(session, user, _input(session, user, ids, claim, "新值", item=item))
        assert error.value.code == "STATE_ILLEGAL"


def test_archive_is_idempotent_and_different_claims_get_assertions(env) -> None:
    session, user, ids = env
    item = _item(session, user, ids, value="旧值", confirmed=True)
    first_claim = _claim(session, ids)
    first = archive_claim(session, user, _input(session, user, ids, first_claim, "新值", item=item, confirm_replace=True))
    session.commit()
    second = archive_claim(session, user, _input(session, user, ids, first_claim, "新值", item=item, confirm_replace=True))
    assert second.assertion_id == first.assertion_id
    other_claim = _claim(session, ids)
    third = archive_claim(session, user, _input(session, user, ids, other_claim, "新值", item=item))
    assert third.assertion_id != first.assertion_id
    count = session.scalar(
        text("SELECT count(*) FROM source_assertions WHERE origin_claim_id IN (:a,:b)"),
        {"a": first_claim.id, "b": other_claim.id},
    )
    assert count == 2


def test_archive_retry_after_item_moves_on_is_still_idempotent(env) -> None:
    session, user, ids = env
    item = _item(session, user, ids, value="旧值", confirmed=True)
    original_claim = _claim(session, ids)
    original = archive_claim(
        session,
        user,
        _input(session, user, ids, original_claim, "第一次值", item=item, confirm_replace=True),
    )
    session.commit()
    later_claim = _claim(session, ids)
    archive_claim(
        session,
        user,
        _input(session, user, ids, later_claim, "后来值", item=item, confirm_replace=True),
    )
    session.commit()
    retried = archive_claim(
        session,
        user,
        _input(session, user, ids, original_claim, "第一次值", item=item, confirm_replace=True),
    )
    assert retried.assertion_id == original.assertion_id
    assert session.scalar(
        text("SELECT count(*) FROM source_assertions WHERE origin_claim_id = :claim"),
        {"claim": original_claim.id},
    ) == 1


def test_archive_rejects_foreign_user(env) -> None:
    session, _user, ids = env
    item = _item(session, _user, ids, value="旧值", confirmed=True)
    claim = _claim(session, ids)
    stranger = CurrentUser(
        id=uuid.uuid4(),
        email="stranger@example.com",
        display_name="Stranger",
        role="user",
        created_at=datetime.now(timezone.utc),
    )
    with pytest.raises(AppError) as error:
        archive_claim(session, stranger, _input(session, _user, ids, claim, "新值", item=item))
    assert error.value.code == "OVERREACH"


def test_archive_rollback_leaves_no_item_or_assertion(env) -> None:
    session, user, ids = env
    claim = _claim(session, ids)
    archive_claim(
        session,
        user,
        _input(
            session,
            user,
            ids,
            claim,
            "新值",
            new_item=ArchiveNewItem(name="押金", category="cost", nature="fact", value_type="text"),
        ),
    )
    session.rollback()
    assert session.scalar(text("SELECT count(*) FROM information_items WHERE property_id = :p"), {"p": ids["property"]}) == 0
    assert session.scalar(
        text("SELECT count(*) FROM source_assertions WHERE origin_claim_id = :claim"),
        {"claim": claim.id},
    ) == 0


def test_concurrent_same_claim_creates_one_assertion(env) -> None:
    session, user, ids = env
    item = _item(session, user, ids, value="旧值", confirmed=True)
    claim = _claim(session, ids)
    payload = _input(session, user, ids, claim, "旧值", item=item)
    session.commit()

    engine = create_db_engine(os.environ["DATABASE_URL"])
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    barrier = threading.Barrier(2)

    def worker() -> tuple[str, uuid.UUID | None]:
        with factory() as worker_session:
            barrier.wait()
            try:
                result = archive_claim(worker_session, user, payload)
                worker_session.commit()
                return ("ok", result.assertion_id)
            except Exception:
                worker_session.rollback()
                raise

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [future.result() for future in (pool.submit(worker), pool.submit(worker))]
    finally:
        engine.dispose()

    assert [status for status, _ in results] == ["ok", "ok"]
    assert len({assertion_id for _, assertion_id in results}) == 1
    assert session.scalar(
        text("SELECT count(*) FROM source_assertions WHERE origin_claim_id = :claim"),
        {"claim": claim.id},
    ) == 1
