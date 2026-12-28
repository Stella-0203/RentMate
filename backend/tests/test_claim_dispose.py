"""M07-C dispose service tests on the real PostgreSQL test schema."""

import hashlib
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import Settings
from app.db.models import import_all_models
from app.db.session import create_db_engine, get_db
from app.main import create_app
from app.modules.identity.api import get_current_user
from app.modules.archive.item_models import (
    DifferenceRecord,
    InformationItem,
    SourceAssertion,
)
from app.modules.archive.item_schemas import ItemCreate
from app.modules.archive.items_service import (
    confirm_item,
    create_manual_item,
    exclude_item,
)
from app.modules.extraction.models import ExtractedClaim
from app.modules.extraction.queries import ClaimQuery
from app.modules.extraction.schemas import (
    ArchiveDisposeIn,
    ArchiveNewItemIn,
    ArchiveValueIn,
    OtherDisposeIn,
)
from app.modules.extraction.service import dispose, persist_from_job
from app.modules.extraction import service as extraction_service
from app.modules.extraction import repo as extraction_repo
from app.modules.agent.jobs import ClaimedJob
from app.modules.agent.schemas import CandidateLocator, Claim, Claims
from app.modules.identity.schemas import CurrentUser
from app.modules.issue.models import Issue, IssueLink
from app.modules.issue.schemas import IssueCreate
from app.modules.issue import service as issue_service
from app.shared.errors import AppError

import_all_models()

_PREFIX = "m07-dispose-"


@pytest.fixture
def env():
    engine = create_db_engine(os.environ["DATABASE_URL"])
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = factory()
    ids = {name: uuid.uuid4() for name in (
        "user", "plan", "property", "communication", "version", "viewing",
        "observation", "comm_job", "view_job",
    )}
    with session.begin():
        session.execute(
            text(
                "INSERT INTO users (id,email,password_hash,display_name,role,status) "
                "VALUES (:id,:email,'test-only-not-a-real-hash','M07 Disposer','user','active')"
            ),
            {"id": ids["user"], "email": f"{_PREFIX}{ids['user']}@example.com"},
        )
        session.execute(
            text("INSERT INTO rental_plans (id,user_id,name) VALUES (:id,:uid,'m07-dispose')"),
            {"id": ids["plan"], "uid": ids["user"]},
        )
        session.execute(
            text("INSERT INTO properties (id,plan_id,name) VALUES (:id,:pid,'m07-dispose')"),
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
        for job_id, task_type, target_type, target_id, key in (
            (ids["comm_job"], "extract_commitments", "communication_version", ids["version"], "m07-dispose-comm"),
            (ids["view_job"], "organize_observation", "viewing_record", ids["viewing"], "m07-dispose-view"),
        ):
            session.execute(
                text(
                    "INSERT INTO agent_jobs "
                    "(id,user_id,plan_id,task_type,target_type,target_id,status,payload,enqueue_key,finished_at) "
                    "VALUES (:id,:uid,:plan,:task,:target_type,:target_id,'succeeded','{}'::jsonb,:key,now())"
                ),
                {
                    "id": job_id,
                    "uid": ids["user"],
                    "plan": ids["plan"],
                    "task": task_type,
                    "target_type": target_type,
                    "target_id": target_id,
                    "key": key,
                },
            )
    user = CurrentUser(
        id=ids["user"],
        email=f"{_PREFIX}{ids['user']}@example.com",
        display_name="M07 Disposer",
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
    with session.begin():
        session.execute(text("SELECT set_config('rentmate.history_maintenance','on',true)"))
        property_id = ids["property"]
        session.execute(
            text(
                "UPDATE information_items SET baseline_assertion_id=NULL, confirm_status='pending' "
                "WHERE property_id=:pid"
            ),
            {"pid": property_id},
        )
        item_filter = "item_id IN (SELECT id FROM information_items WHERE property_id=:pid)"
        session.execute(
            text(f"UPDATE source_assertions SET revision_of=NULL, superseded_by=NULL WHERE {item_filter}"),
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
            text("DELETE FROM extracted_claims WHERE property_id=:pid"),
            {"pid": property_id},
        )
        session.execute(
            text("DELETE FROM agent_jobs WHERE user_id=:uid"),
            {"uid": ids["user"]},
        )
        session.execute(
            text("DELETE FROM issue_links WHERE issue_id IN (SELECT id FROM issues WHERE property_id=:pid)"),
            {"pid": property_id},
        )
        session.execute(
            text("DELETE FROM issue_logs WHERE issue_id IN (SELECT id FROM issues WHERE property_id=:pid)"),
            {"pid": property_id},
        )
        session.execute(text("DELETE FROM issues WHERE property_id=:pid"), {"pid": property_id})
        session.execute(
            text("DELETE FROM viewing_observations WHERE viewing_record_id=:vid"),
            {"vid": ids["viewing"]},
        )
        session.execute(text("DELETE FROM viewing_records WHERE id=:vid"), {"vid": ids["viewing"]})
        session.execute(
            text("DELETE FROM communication_versions WHERE record_id=:cid"),
            {"cid": ids["communication"]},
        )
        session.execute(
            text("DELETE FROM communication_records WHERE id=:cid"),
            {"cid": ids["communication"]},
        )
        session.execute(text("DELETE FROM information_items WHERE property_id=:pid"), {"pid": property_id})
        session.execute(text("DELETE FROM properties WHERE id=:pid"), {"pid": property_id})
        session.execute(text("DELETE FROM rental_plans WHERE id=:plid"), {"plid": ids["plan"]})
        session.execute(text("DELETE FROM users WHERE id=:uid"), {"uid": ids["user"]})


def _claim(
    session: Session,
    ids: dict[str, uuid.UUID],
    *,
    source_type: str = "communication",
    job: str = "comm_job",
    content: str = "承诺内容",
    excerpt: str = "原文摘录",
    target_item_code: str | None = None,
    target_item_name: str | None = None,
    condition_label: str | None = None,
) -> ExtractedClaim:
    row = ExtractedClaim(
        property_id=ids["property"],
        source_type=source_type,
        communication_version_id=ids["version"] if source_type == "communication" else None,
        viewing_observation_id=ids["observation"] if source_type == "viewing_observation" else None,
        claim_type="commitment",
        content=content,
        excerpt=excerpt,
        target_item_code=target_item_code,
        target_item_name=target_item_name,
        condition_label=condition_label,
        disposition="pending",
        agent_job_id=ids[job],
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
    confirmed: bool = True,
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


def _archive(
    claim: ExtractedClaim,
    *,
    item: InformationItem | None = None,
    new_item: ArchiveNewItemIn | None = None,
    value_text: str = "新值",
    expected: int | None = None,
    confirm_replace: bool = False,
    content: str | None = None,
) -> ArchiveDisposeIn:
    return ArchiveDisposeIn(
        action="archive",
        content=content,
        target_item_id=item.id if item is not None else None,
        new_item=new_item,
        value=ArchiveValueIn(value_text=value_text),
        expected_item_version=expected,
        confirm_replace=confirm_replace,
    )


def test_archive_requires_explicit_value_and_rejects_archive_fields_on_other_actions() -> None:
    target = uuid.uuid4()
    with pytest.raises(ValidationError):
        ArchiveDisposeIn(action="archive", target_item_id=target, content="不能兜底")
    with pytest.raises(ValidationError):
        OtherDisposeIn(action="keep", target_item_id=target)
    with pytest.raises(ValidationError):
        ArchiveValueIn(value_number="4200")


def test_hard_delete_of_disposed_claim_user_is_blocked_by_check(env) -> None:
    """W3-C D-W3C-04: the SET NULL path fails instead of leaving a disposed null."""
    session, _user, ids = env
    claim = _claim(session, ids, content="需要保留处置人")
    disposed_user = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO users (id,email,password_hash,display_name,role,status) "
            "VALUES (:id,:email,'test-only-not-a-real-hash','Disposed','user','active')"
        ),
        {"id": disposed_user, "email": f"{_PREFIX}disposed-{disposed_user}@example.com"},
    )
    session.execute(
        text(
            "UPDATE extracted_claims "
            "SET disposition='kept', disposed_by=:uid, disposed_at=now() "
            "WHERE id=:id"
        ),
        {"uid": disposed_user, "id": claim.id},
    )
    session.flush()

    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.execute(
                text("DELETE FROM users WHERE id=:id"),
                {"id": disposed_user},
            )
            session.flush()

    session.expire_all()
    current = session.get(ExtractedClaim, claim.id)
    assert current is not None
    assert current.disposition == "kept"
    assert current.disposed_by == disposed_user


def test_archive_new_item_from_current_claim(env) -> None:
    session, user, ids = env
    claim = _claim(session, ids, content="新承诺")
    payload = _archive(
        claim,
        new_item=ArchiveNewItemIn(
            name="押金",
            category="cost",
            nature="fact",
            value_type="text",
        ),
        value_text="押一付三",
        content="用户修改后的承诺",
    )
    result = dispose(session, user, claim.id, payload)
    session.commit()
    assert result.disposition == "archived"
    assert result.resulting_item_id is not None
    assert result.content_modified is True
    assert result.available_for_verification is True
    session.refresh(claim)
    assert claim.disposition == "archived"
    assert claim.resulting_item_id == result.resulting_item_id
    assert claim.resulting_assertion_id is not None
    assert claim.original_content == "新承诺"
    assertion = session.get(SourceAssertion, claim.resulting_assertion_id)
    assert assertion is not None and assertion.origin_claim_id == claim.id
    item = session.get(InformationItem, result.resulting_item_id)
    assert item is not None and item.confirm_status == "confirmed"


def test_archive_viewing_claim_uses_latest_organize_job(env) -> None:
    session, user, ids = env
    claim = _claim(session, ids, source_type="viewing_observation", job="view_job")
    result = dispose(
        session,
        user,
        claim.id,
        _archive(
            claim,
            new_item=ArchiveNewItemIn(
                name="采光",
                category="condition",
                nature="fact",
                value_type="text",
            ),
            value_text="采光良好",
        ),
    )
    session.commit()
    assert result.disposition == "archived"
    assertion = session.get(SourceAssertion, claim.resulting_assertion_id)
    assert assertion is not None
    assert assertion.source_type == "viewing_observation"
    assert assertion.viewing_observation_id == ids["observation"]


def test_archive_pending_and_confirmed_same_item(env) -> None:
    session, user, ids = env
    pending = _item(session, user, ids, value="旧值", confirmed=False)
    pending_claim = _claim(session, ids, content="新值")
    pending_result = dispose(
        session, user, pending_claim.id, _archive(pending_claim, item=pending, value_text="新值")
    )
    session.commit()
    assert pending_result.disposition == "archived"
    session.refresh(pending)
    assert pending.confirm_status == "confirmed"
    assert pending.baseline_value_text == "新值"

    same = _item(session, user, ids, value="同值", confirmed=True)
    baseline = same.baseline_assertion_id
    same_claim = _claim(session, ids, content="同值")
    same_result = dispose(
        session, user, same_claim.id, _archive(same_claim, item=same, value_text="同值")
    )
    session.commit()
    assert same_result.disposition == "archived"
    session.refresh(same)
    assert same.baseline_assertion_id == baseline


def test_archive_rejects_recheck_excluded_and_open_difference(env) -> None:
    session, user, ids = env
    recheck = _item(session, user, ids, value="旧值")
    recheck.confirm_status = "recheck"
    recheck_claim = _claim(session, ids, content="新值")
    with pytest.raises(AppError) as recheck_error:
        dispose(session, user, recheck_claim.id, _archive(recheck_claim, item=recheck, value_text="新值"))
    assert recheck_error.value.code == "STATE_ILLEGAL"

    excluded = _item(session, user, ids, value="旧值")
    exclude_item(session, user, excluded.id, excluded.version)
    excluded_claim = _claim(session, ids, content="新值")
    with pytest.raises(AppError) as excluded_error:
        dispose(session, user, excluded_claim.id, _archive(excluded_claim, item=excluded, value_text="新值"))
    assert excluded_error.value.code == "STATE_ILLEGAL"

    open_diff = _item(session, user, ids, value="旧值")
    session.add(DifferenceRecord(item_id=open_diff.id, status="open"))
    session.flush()
    diff_claim = _claim(session, ids, content="新值")
    with pytest.raises(AppError) as diff_error:
        dispose(session, user, diff_claim.id, _archive(diff_claim, item=open_diff, value_text="新值"))
    assert diff_error.value.code == "STATE_ILLEGAL"


def test_archive_replay_and_changed_terminal_request(env) -> None:
    session, user, ids = env
    claim = _claim(session, ids)
    payload = _archive(
        claim,
        new_item=ArchiveNewItemIn(name="押金", category="cost", nature="fact", value_type="text"),
        value_text="押一付三",
    )
    first = dispose(session, user, claim.id, payload)
    session.commit()
    repeated = dispose(session, user, claim.id, payload)
    assert repeated.resulting_item_id == first.resulting_item_id
    assert repeated.disposition == "archived"
    assert session.scalar(
        text("SELECT count(*) FROM source_assertions WHERE origin_claim_id=:cid"),
        {"cid": claim.id},
    ) == 1

    changed_content = _archive(
        claim,
        new_item=ArchiveNewItemIn(name="押金", category="cost", nature="fact", value_type="text"),
        value_text="押一付三",
        content="不同内容",
    )
    with pytest.raises(AppError) as content_error:
        dispose(session, user, claim.id, changed_content)
    assert content_error.value.code == "STATE_ILLEGAL"


def test_archive_confirmed_different_requires_then_replaces(env) -> None:
    session, user, ids = env
    item = _item(session, user, ids, value="旧值")
    claim = _claim(session, ids, content="新值")
    with pytest.raises(AppError) as error:
        dispose(session, user, claim.id, _archive(claim, item=item, value_text="新值"))
    assert error.value.code == "STATE_ILLEGAL"
    assert error.value.details["reason"] == "confirm_replace_required"
    assert error.value.details["item_id"] == str(item.id)
    assert error.value.details["item_version"] == item.version
    session.refresh(claim)
    assert claim.disposition == "pending"
    assert claim.resulting_assertion_id is None

    old_version = item.version
    result = dispose(
        session,
        user,
        claim.id,
        _archive(
            claim,
            item=item,
            value_text="新值",
            expected=error.value.details["item_version"],
            confirm_replace=True,
        ),
    )
    session.commit()
    assert result.disposition == "archived"
    session.refresh(item)
    assert item.baseline_value_text == "新值"
    assert item.version == old_version + 1


def test_archive_version_conflict_has_expected_and_actual(env) -> None:
    session, user, ids = env
    item = _item(session, user, ids, value="旧值")
    claim = _claim(session, ids, content="新值")
    with pytest.raises(AppError) as error:
        dispose(
            session,
            user,
            claim.id,
            _archive(
                claim,
                item=item,
                value_text="新值",
                expected=item.version + 1,
                confirm_replace=True,
            ),
        )
    assert error.value.code == "VERSION_CONFLICT"
    assert error.value.details == {
        "expected_version": item.version + 1,
        "actual_version": item.version,
    }
    session.refresh(claim)
    assert claim.disposition == "pending"


def test_history_round_is_read_only(env) -> None:
    session, user, ids = env
    claim = _claim(session, ids)
    new_version = uuid.uuid4()
    new_job = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO communication_versions "
            "(id,record_id,version_no,content,change_type,created_by) "
            "VALUES (:id,:rid,2,'新版本','edit',:uid)"
        ),
        {"id": new_version, "rid": ids["communication"], "uid": ids["user"]},
    )
    session.execute(
        text("UPDATE communication_records SET current_version_no=2 WHERE id=:id"),
        {"id": ids["communication"]},
    )
    session.execute(
        text(
            "INSERT INTO agent_jobs "
            "(id,user_id,plan_id,task_type,target_type,target_id,status,payload,enqueue_key,finished_at) "
            "VALUES (:id,:uid,:plan,'extract_commitments','communication_version',:target,'succeeded',"
            "'{}'::jsonb,:key,now())"
        ),
        {
            "id": new_job,
            "uid": ids["user"],
            "plan": ids["plan"],
            "target": new_version,
            "key": "m07-dispose-comm-2",
        },
    )
    with pytest.raises(AppError) as error:
        dispose(session, user, claim.id, _archive(claim, new_item=ArchiveNewItemIn(
            name="押金", category="cost", nature="fact", value_type="text"
        )))
    assert error.value.code == "STATE_ILLEGAL"
    assert "历史" in error.value.message


def test_foreign_user_is_rejected(env) -> None:
    session, user, ids = env
    claim = _claim(session, ids)
    stranger = CurrentUser(
        id=uuid.uuid4(),
        email="stranger@example.com",
        display_name="Stranger",
        role="user",
        created_at=datetime.now(timezone.utc),
    )
    with pytest.raises(AppError) as error:
        dispose(session, stranger, claim.id, _archive(claim, new_item=ArchiveNewItemIn(
            name="押金", category="cost", nature="fact", value_type="text"
        )))
    assert error.value.code == "OVERREACH"


def test_other_actions_update_claim_and_use_m09(env) -> None:
    session, user, ids = env
    create_claim = _claim(session, ids, content="要建问题")
    result = dispose(session, user, create_claim.id, OtherDisposeIn(
        action="create_issue", content="修改后的标题"
    ))
    session.commit()
    assert result.disposition == "issue_created"
    assert result.resulting_issue_id is not None
    issue = session.get(Issue, result.resulting_issue_id)
    assert issue is not None and issue.origin == "claim" and issue.title == "修改后的标题"
    assert create_claim.content == "修改后的标题"
    assert create_claim.resulting_issue_id == issue.id
    assert session.scalar(
        text(
            "SELECT count(*) FROM issue_links WHERE issue_id=:iid "
            "AND target_type='extracted_claim' AND target_id=:cid"
        ),
        {"iid": issue.id, "cid": create_claim.id},
    ) == 1

    link_claim = _claim(session, ids, content="要关联问题")
    issue_row = issue_service.create_issue(
        session,
        user.id,
        ids["property"],
        IssueCreate(title="已有问题"),
        origin="claim",
    )
    linked = dispose(session, user, link_claim.id, OtherDisposeIn(
        action="link_issue", issue_id=issue_row.id
    ))
    session.commit()
    assert linked.disposition == "issue_linked"
    assert linked.resulting_issue_id == issue_row.id
    assert session.scalar(
        text("SELECT count(*) FROM issue_links WHERE issue_id=:iid AND target_type='extracted_claim' AND target_id=:cid"),
        {"iid": issue_row.id, "cid": link_claim.id},
    ) == 1

    keep_claim = _claim(session, ids, content="保留")
    kept = dispose(session, user, keep_claim.id, OtherDisposeIn(action="keep"))
    assert kept.disposition == "kept"
    assert kept.available_for_verification is True

    ignore_claim = _claim(session, ids, content="忽略")
    ignored = dispose(session, user, ignore_claim.id, OtherDisposeIn(action="ignore"))
    assert ignored.disposition == "ignored"
    assert ignored.available_for_verification is False


def test_create_issue_validation_and_idempotency(env) -> None:
    session, user, ids = env
    too_long = _claim(session, ids, content="x" * 201)
    with pytest.raises(AppError) as error:
        dispose(session, user, too_long.id, OtherDisposeIn(action="create_issue"))
    assert error.value.code == "VALIDATION_FAILED"
    session.refresh(too_long)
    assert too_long.disposition == "pending"
    assert session.scalar(text("SELECT count(*) FROM issues WHERE property_id=:pid"), {"pid": ids["property"]}) == 0

    claim = _claim(session, ids, content="正常问题")
    first = dispose(session, user, claim.id, OtherDisposeIn(action="create_issue"))
    session.commit()
    repeated = dispose(session, user, claim.id, OtherDisposeIn(action="create_issue"))
    assert repeated.resulting_issue_id == first.resulting_issue_id
    assert session.scalar(text("SELECT count(*) FROM issues WHERE property_id=:pid"), {"pid": ids["property"]}) == 1
    assert session.scalar(
        text(
            "SELECT count(*) FROM issue_links WHERE issue_id=:iid "
            "AND target_type='extracted_claim' AND target_id=:cid"
        ),
        {"iid": first.resulting_issue_id, "cid": claim.id},
    ) == 1

    with pytest.raises(AppError) as changed:
        dispose(
            session,
            user,
            claim.id,
            OtherDisposeIn(action="create_issue", content="另一标题"),
        )
    assert changed.value.code == "STATE_ILLEGAL"


def test_create_issue_viewing_claim_links_source_and_keeps_reverse_reference(env) -> None:
    session, user, ids = env
    claim = _claim(
        session,
        ids,
        source_type="viewing_observation",
        job="view_job",
        content="看房观察问题",
        excerpt="现场观察原文",
    )
    session.commit()

    first = dispose(
        session,
        user,
        claim.id,
        OtherDisposeIn(action="create_issue", content="看房问题标题"),
    )
    session.commit()
    assert first.disposition == "issue_created"
    assert first.resulting_issue_id is not None
    issue = session.get(Issue, first.resulting_issue_id)
    assert issue is not None and issue.origin == "claim" and issue.title == "看房问题标题"
    assert claim.resulting_issue_id == issue.id
    assert claim.disposition == "issue_created"
    assert claim.content == "看房问题标题" and claim.original_content == "看房观察问题"
    assert session.scalar(
        text(
            "SELECT count(*) FROM issue_links WHERE issue_id=:iid "
            "AND target_type='extracted_claim' AND target_id=:cid"
        ),
        {"iid": issue.id, "cid": claim.id},
    ) == 1

    repeated = dispose(
        session,
        user,
        claim.id,
        OtherDisposeIn(action="create_issue", content="看房问题标题"),
    )
    session.commit()
    assert repeated.resulting_issue_id == first.resulting_issue_id
    assert session.scalar(
        text("SELECT count(*) FROM issues WHERE property_id=:pid"),
        {"pid": ids["property"]},
    ) == 1
    assert session.scalar(
        text("SELECT count(*) FROM issue_links WHERE issue_id=:iid"),
        {"iid": issue.id},
    ) == 1


def test_create_issue_rolls_back_issue_link_and_claim_when_link_fails(env, monkeypatch) -> None:
    session, user, ids = env
    claim = _claim(session, ids, content="回滚原内容")
    session.commit()

    def boom(*_args, **_kwargs):
        raise RuntimeError("link failure")

    monkeypatch.setattr(issue_service, "add_claim_link", boom)
    with pytest.raises(RuntimeError, match="link failure"):
        dispose(
            session,
            user,
            claim.id,
            OtherDisposeIn(action="create_issue", content="回滚新标题"),
        )
    session.rollback()
    assert session.scalar(
        text("SELECT count(*) FROM issues WHERE property_id=:pid"),
        {"pid": ids["property"]},
    ) == 0
    assert session.scalar(
        text(
            "SELECT count(*) FROM issue_links WHERE issue_id IN "
            "(SELECT id FROM issues WHERE property_id=:pid)"
        ),
        {"pid": ids["property"]},
    ) == 0
    current = session.get(ExtractedClaim, claim.id)
    assert current is not None
    assert current.disposition == "pending"
    assert current.content == "回滚原内容"
    assert current.resulting_issue_id is None


def test_create_issue_rolls_back_issue_link_and_claim_when_claim_update_fails(env, monkeypatch) -> None:
    session, user, ids = env
    claim = _claim(session, ids, content="回滚原内容二")
    session.commit()

    def boom(*_args, **_kwargs):
        raise RuntimeError("claim update failure")

    monkeypatch.setattr(extraction_service, "_apply_content", boom)
    with pytest.raises(RuntimeError, match="claim update failure"):
        dispose(
            session,
            user,
            claim.id,
            OtherDisposeIn(action="create_issue", content="回滚新标题二"),
        )
    session.rollback()
    assert session.scalar(
        text("SELECT count(*) FROM issues WHERE property_id=:pid"),
        {"pid": ids["property"]},
    ) == 0
    assert session.scalar(
        text(
            "SELECT count(*) FROM issue_links WHERE issue_id IN "
            "(SELECT id FROM issues WHERE property_id=:pid)"
        ),
        {"pid": ids["property"]},
    ) == 0
    current = session.get(ExtractedClaim, claim.id)
    assert current is not None
    assert current.disposition == "pending"
    assert current.content == "回滚原内容二"


def test_create_issue_rejects_foreign_claim_and_cross_property_link(env) -> None:
    session, user, ids = env
    claim = _claim(session, ids, content="别人的条目")
    session.commit()
    stranger = CurrentUser(
        id=uuid.uuid4(),
        email="m07-foreign@example.com",
        display_name="Foreign",
        role="user",
        created_at=datetime.now(timezone.utc),
    )
    with pytest.raises(AppError) as foreign:
        dispose(
            session,
            stranger,
            claim.id,
            OtherDisposeIn(action="create_issue", content="越权问题"),
        )
    assert foreign.value.code == "OVERREACH"
    session.rollback()
    assert session.scalar(
        text("SELECT count(*) FROM issues WHERE property_id=:pid"),
        {"pid": ids["property"]},
    ) == 0
    assert session.scalar(
        text(
            "SELECT count(*) FROM issue_links WHERE issue_id IN "
            "(SELECT id FROM issues WHERE property_id=:pid)"
        ),
        {"pid": ids["property"]},
    ) == 0

    second_property_id = uuid.uuid4()
    second_issue_id = None
    try:
        session.execute(
            text(
                "INSERT INTO properties (id, plan_id, name) "
                "VALUES (:pid, :plan, 'm07-dispose-second')"
            ),
            {"pid": second_property_id, "plan": ids["plan"]},
        )
        issue_row = issue_service.create_issue(
            session,
            user.id,
            second_property_id,
            IssueCreate(title="其他房源问题"),
            origin="manual",
        )
        second_issue_id = issue_row.id
        session.commit()
        cross_claim = _claim(session, ids, content="跨房源关联")
        session.commit()
        with pytest.raises(AppError) as cross:
            dispose(
                session,
                user,
                cross_claim.id,
                OtherDisposeIn(action="link_issue", issue_id=second_issue_id),
            )
        assert cross.value.code == "VALIDATION_FAILED"
        session.rollback()
        current = session.get(ExtractedClaim, cross_claim.id)
        assert current is not None and current.disposition == "pending"
        assert session.scalar(
            text("SELECT count(*) FROM issue_links WHERE issue_id=:iid"),
            {"iid": second_issue_id},
        ) == 0
    finally:
        session.rollback()
        if second_issue_id is not None:
            session.execute(
                text("DELETE FROM issue_links WHERE issue_id=:iid"),
                {"iid": second_issue_id},
            )
            session.execute(
                text("DELETE FROM issue_logs WHERE issue_id=:iid"),
                {"iid": second_issue_id},
            )
            session.execute(
                text("DELETE FROM issues WHERE id=:iid"),
                {"iid": second_issue_id},
            )
        session.execute(
            text("DELETE FROM properties WHERE id=:pid"),
            {"pid": second_property_id},
        )
        session.commit()


def test_link_issue_viewing_422_and_repeat(env) -> None:
    session, user, ids = env
    issue_row = issue_service.create_issue(
        session,
        user.id,
        ids["property"],
        IssueCreate(title="关联目标"),
        origin="manual",
    )
    session.flush()
    viewing_claim = _claim(
        session, ids, source_type="viewing_observation", job="view_job"
    )
    with pytest.raises(AppError) as viewing_error:
        dispose(
            session,
            user,
            viewing_claim.id,
            OtherDisposeIn(action="link_issue", issue_id=issue_row.id),
        )
    assert viewing_error.value.code == "VALIDATION_FAILED"
    assert session.scalar(
        text("SELECT count(*) FROM issue_links WHERE issue_id=:iid"), {"iid": issue_row.id}
    ) == 0

    missing_claim = _claim(session, ids)
    with pytest.raises(AppError) as missing_error:
        dispose(
            session,
            user,
            missing_claim.id,
            OtherDisposeIn(action="link_issue", issue_id=uuid.uuid4()),
        )
    assert missing_error.value.code == "OVERREACH"
    session.refresh(missing_claim)
    assert missing_claim.disposition == "pending"

    claim = _claim(session, ids)
    first = dispose(
        session,
        user,
        claim.id,
        OtherDisposeIn(action="link_issue", issue_id=issue_row.id),
    )
    session.commit()
    repeated = dispose(
        session,
        user,
        claim.id,
        OtherDisposeIn(action="link_issue", issue_id=issue_row.id),
    )
    assert repeated.resulting_issue_id == first.resulting_issue_id
    assert session.scalar(
        text("SELECT count(*) FROM issue_links WHERE issue_id=:iid AND target_id=:cid"),
        {"iid": issue_row.id, "cid": claim.id},
    ) == 1

    other_issue = issue_service.create_issue(
        session,
        user.id,
        ids["property"],
        IssueCreate(title="另一个目标"),
        origin="manual",
    )
    session.flush()
    with pytest.raises(AppError) as changed:
        dispose(
            session,
            user,
            claim.id,
            OtherDisposeIn(action="link_issue", issue_id=other_issue.id),
        )
    assert changed.value.code == "STATE_ILLEGAL"


def test_keep_and_ignore_have_no_archive_or_issue_side_effects(env) -> None:
    session, user, ids = env
    item_count = session.scalar(
        text("SELECT count(*) FROM information_items WHERE property_id=:pid"),
        {"pid": ids["property"]},
    )
    assertion_count = session.scalar(
        text(
            "SELECT count(*) FROM source_assertions WHERE item_id IN "
            "(SELECT id FROM information_items WHERE property_id=:pid)"
        ),
        {"pid": ids["property"]},
    )
    issue_count = session.scalar(
        text("SELECT count(*) FROM issues WHERE property_id=:pid"), {"pid": ids["property"]}
    )

    keep_claim = _claim(session, ids, content="保留")
    kept = dispose(session, user, keep_claim.id, OtherDisposeIn(action="keep"))
    session.commit()
    assert kept.disposition == "kept"
    assert kept.available_for_verification is True
    session.refresh(keep_claim)
    assert keep_claim.disposed_by == user.id
    assert keep_claim.disposed_at is not None

    ignored_claim = _claim(session, ids, content="忽略")
    ignored = dispose(session, user, ignored_claim.id, OtherDisposeIn(action="ignore"))
    session.commit()
    assert ignored.disposition == "ignored"
    assert ignored.available_for_verification is False

    assert session.scalar(
        text("SELECT count(*) FROM information_items WHERE property_id=:pid"),
        {"pid": ids["property"]},
    ) == item_count
    assert session.scalar(
        text(
            "SELECT count(*) FROM source_assertions WHERE item_id IN "
            "(SELECT id FROM information_items WHERE property_id=:pid)"
        ),
        {"pid": ids["property"]},
    ) == assertion_count
    assert session.scalar(
        text("SELECT count(*) FROM issues WHERE property_id=:pid"), {"pid": ids["property"]}
    ) == issue_count

    with pytest.raises(AppError) as changed:
        dispose(session, user, keep_claim.id, OtherDisposeIn(action="ignore"))
    assert changed.value.code == "STATE_ILLEGAL"


def _api_db(session: Session):
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    else:
        session.commit()


def _db_dependency(session: Session):
    yield from _api_db(session)


def test_dispose_api_returns_claim_and_supports_confirmation(tmp_path: Path, env) -> None:
    session, user, ids = env
    item = _item(session, user, ids, value="旧值")
    claim = _claim(session, ids, content="新值")
    session.commit()
    app = create_app(
        Settings(
            _env_file=None,
            database_url=os.environ["DATABASE_URL"],
            storage_dir=str(tmp_path / "uploads"),
            llm_enabled=False,
        )
    )
    def _db_override():
        yield from _db_dependency(session)

    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_current_user] = lambda: user
    token = "m07-csrf-token"
    body = {
        "action": "archive",
        "content": "房东同意月租 4200 元",
        "target_item_id": str(item.id),
        "value": {"value_text": "新值"},
    }
    try:
        with TestClient(app, headers={"Origin": "http://testserver"}) as client:
            client.cookies.set("csrf_token", token)
            first = client.post(
                f"/api/v1/claims/{claim.id}/dispose",
                json=body,
                headers={"x-csrf-token": token},
            )
            assert first.status_code == 409, first.text
            details = first.json()["details"]
            assert details["reason"] == "confirm_replace_required"
            assert details["item_id"] == str(item.id)

            body["confirm_replace"] = True
            body["expected_item_version"] = details["item_version"]
            second = client.post(
                f"/api/v1/claims/{claim.id}/dispose",
                json=body,
                headers={"x-csrf-token": token},
            )
            assert second.status_code == 200, second.text
            assert second.json()["disposition"] == "archived"
            assert second.json()["resulting_item_id"] == str(item.id)
            assert second.json()["content_modified"] is True
    finally:
        app.dependency_overrides.clear()
    session.refresh(claim)
    assert claim.disposition == "archived"


def test_create_issue_api_exposes_claim_link_label_and_missing_target_fallback(
    tmp_path: Path, env
) -> None:
    session, user, ids = env
    long_content = "甲" * 100
    claim = _claim(session, ids, content=long_content)
    session.commit()
    app = create_app(
        Settings(
            _env_file=None,
            database_url=os.environ["DATABASE_URL"],
            storage_dir=str(tmp_path / "uploads"),
            llm_enabled=False,
        )
    )

    def _db_override():
        yield from _db_dependency(session)

    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_current_user] = lambda: user
    token = "m07-csrf-token"
    try:
        with TestClient(app, headers={"Origin": "http://testserver"}) as client:
            client.cookies.set("csrf_token", token)
            first = client.post(
                f"/api/v1/claims/{claim.id}/dispose",
                json={"action": "create_issue"},
                headers={"x-csrf-token": token},
            )
            assert first.status_code == 200, first.text
            body = first.json()
            assert body["disposition"] == "issue_created"
            assert body["content_modified"] is False
            issue_id = body["resulting_issue_id"]
            assert issue_id

            detail = client.get(f"/api/v1/issues/{issue_id}")
            assert detail.status_code == 200, detail.text
            links = detail.json()["links"]
            assert len(links) == 1
            assert links[0]["target_type"] == "extracted_claim"
            assert links[0]["target_id"] == str(claim.id)
            assert links[0]["label"] == "甲" * 80 + "…"

            claims_page = client.get(
                f"/api/v1/communications/{ids['communication']}/claims?include_history=true"
            )
            assert claims_page.status_code == 200, claims_page.text
            claim_view = next(
                item for item in claims_page.json()["items"] if item["id"] == str(claim.id)
            )
            assert claim_view["disposition"] == "issue_created"
            assert claim_view["resulting_issue_id"] == issue_id

            repeated = client.post(
                f"/api/v1/claims/{claim.id}/dispose",
                json={"action": "create_issue"},
                headers={"x-csrf-token": token},
            )
            assert repeated.status_code == 200, repeated.text
            assert repeated.json()["resulting_issue_id"] == issue_id
            assert len(client.get(f"/api/v1/issues/{issue_id}").json()["links"]) == 1

            # A missing/failed source row must degrade to the stored target id,
            # never 500 or fabricate claim content.
            missing_id = uuid.uuid4()
            session.execute(
                text(
                    "INSERT INTO issue_links (issue_id, target_type, target_id) "
                    "VALUES (:iid, 'extracted_claim', :tid)"
                ),
                {"iid": uuid.UUID(issue_id), "tid": missing_id},
            )
            session.commit()
            fallback = client.get(f"/api/v1/issues/{issue_id}")
            assert fallback.status_code == 200, fallback.text
            fallback_links = fallback.json()["links"]
            missing_link = next(
                link for link in fallback_links if link["target_id"] == str(missing_id)
            )
            assert missing_link["target_type"] == "extracted_claim"
            assert missing_link["label"] == str(missing_id)
    finally:
        app.dependency_overrides.clear()


def test_alignment_and_eligibility_queries_are_read_only(env) -> None:
    session, user, ids = env
    claim = _claim(session, ids, content="新承诺")
    claim.target_item_name = "押金"
    session.commit()
    pending_eligibility = ClaimQuery.eligibility_for_claim(session, user, claim)
    pending_alignment = ClaimQuery.alignment_for_claim(session, user, claim)
    assert pending_eligibility.participation == "none"
    assert pending_alignment.status == "not_eligible"

    result = dispose(
        session,
        user,
        claim.id,
        _archive(
            claim,
            new_item=ArchiveNewItemIn(
                name="押金", category="cost", nature="fact", value_type="text"
            ),
            value_text="押一付三",
        ),
    )
    session.commit()
    item_count = session.scalar(
        text("SELECT count(*) FROM information_items WHERE property_id=:pid"),
        {"pid": ids["property"]},
    )
    assertion_count = session.scalar(
        text("SELECT count(*) FROM source_assertions WHERE item_id IN "
             "(SELECT id FROM information_items WHERE property_id=:pid)"),
        {"pid": ids["property"]},
    )
    eligibility = ClaimQuery.eligibility_for_claim(session, user, claim)
    alignment = ClaimQuery.alignment_for_claim(session, user, claim)
    assert eligibility.participation == "archive"
    assert eligibility.available_for_verification is True
    assert alignment.status == "matched"
    assert alignment.suggested_item_id == result.resulting_item_id
    assert session.scalar(
        text("SELECT count(*) FROM information_items WHERE property_id=:pid"),
        {"pid": ids["property"]},
    ) == item_count
    assert session.scalar(
        text("SELECT count(*) FROM source_assertions WHERE item_id IN "
             "(SELECT id FROM information_items WHERE property_id=:pid)"),
        {"pid": ids["property"]},
    ) == assertion_count


def _worker_engine():
    return create_db_engine(os.environ["DATABASE_URL"])


def test_concurrent_same_claim_archive_creates_one_item_and_assertion(env) -> None:
    session, user, ids = env
    claim = _claim(session, ids, content="并发承诺")
    payload = _archive(
        claim,
        new_item=ArchiveNewItemIn(
            name="并发押金", category="cost", nature="fact", value_type="text"
        ),
        value_text="押一付三",
    )
    session.commit()
    engine = _worker_engine()
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    barrier = threading.Barrier(2)

    def worker():
        with factory() as db:
            barrier.wait()
            result = dispose(db, user, claim.id, payload)
            db.commit()
            return result

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [future.result() for future in (pool.submit(worker), pool.submit(worker))]
    finally:
        engine.dispose()

    assert {result.resulting_item_id for result in results} == {results[0].resulting_item_id}
    assert session.scalar(
        text("SELECT count(*) FROM source_assertions WHERE origin_claim_id=:cid"),
        {"cid": claim.id},
    ) == 1
    assert session.scalar(
        text("SELECT count(*) FROM information_items WHERE property_id=:pid AND name='并发押金'"),
        {"pid": ids["property"]},
    ) == 1
    session.refresh(claim)
    assert claim.disposition == "archived"


def test_same_claim_locked_after_a_committed_action_sees_fresh_state(env) -> None:
    session, user, ids = env
    claim = _claim(session, ids, content="并发不同处置")
    payload = _archive(
        claim,
        new_item=ArchiveNewItemIn(
            name="并发不同处置项", category="cost", nature="fact", value_type="text"
        ),
        value_text="存档值",
    )
    session.commit()

    # Preload the claim in the second session's identity map. The first
    # action then commits before the second acquires the row lock. A lock
    # without populate_existing would return this stale pending object and let
    # "keep" clear the archived terminal state.
    stale_session = sessionmaker(bind=session.get_bind(), autoflush=False, expire_on_commit=False)()
    try:
        loaded = extraction_repo.get_owned_claim(stale_session, claim.id, user.id)
        assert loaded is not None and loaded.disposition == "pending"

        result = dispose(session, user, claim.id, payload)
        session.commit()
        assert result.disposition == "archived"
        archived_item_id = result.resulting_item_id

        with pytest.raises(AppError) as caught:
            dispose(
                stale_session,
                user,
                claim.id,
                OtherDisposeIn(action="keep"),
            )
        stale_session.rollback()
        assert caught.value.code == "STATE_ILLEGAL"
        session.refresh(claim)
        assert claim.disposition == "archived"
        assert claim.resulting_item_id == archived_item_id
    finally:
        stale_session.close()


def test_concurrent_different_claims_same_item_obey_version(env) -> None:
    session, user, ids = env
    item = _item(session, user, ids, value="旧值")
    old_version = item.version
    communication_claim = _claim(session, ids, content="新值")
    viewing_claim = _claim(
        session, ids, source_type="viewing_observation", job="view_job", content="新值"
    )
    session.commit()
    payloads = {
        communication_claim.id: _archive(
            communication_claim,
            item=item,
            value_text="新值",
            expected=old_version,
            confirm_replace=True,
        ),
        viewing_claim.id: _archive(
            viewing_claim,
            item=item,
            value_text="新值",
            expected=old_version,
            confirm_replace=True,
        ),
    }
    engine = _worker_engine()
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    barrier = threading.Barrier(2)

    def worker(claim_id, payload):
        with factory() as db:
            barrier.wait()
            try:
                result = dispose(db, user, claim_id, payload)
                db.commit()
                return ("ok", claim_id, result)
            except AppError as exc:
                db.rollback()
                return ("error", claim_id, exc)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(worker, claim_id, payload)
                for claim_id, payload in payloads.items()
            ]
            results = [future.result() for future in futures]
    finally:
        engine.dispose()

    assert sorted(status for status, _, _ in results) == ["error", "ok"]
    success = next(result for status, _, result in results if status == "ok")
    failure = next(result for status, _, result in results if status == "error")
    success_claim_id = next(claim_id for status, claim_id, _ in results if status == "ok")
    assert failure.code == "VERSION_CONFLICT"
    assert success.disposition == "archived"
    session.refresh(item)
    assert item.version == old_version + 1
    assert item.baseline_value_text == "新值"
    assert session.scalar(
        text("SELECT count(*) FROM source_assertions WHERE origin_claim_id=:cid"),
        {"cid": success_claim_id},
    ) == 1
    failed_claim = next(c for c in (communication_claim, viewing_claim) if c.id != success_claim_id)
    session.refresh(failed_claim)
    assert failed_claim.disposition == "pending"


def test_persist_and_dispose_share_the_source_lock(env) -> None:
    session, user, ids = env
    claim = _claim(session, ids, content="同一来源承诺")
    session.commit()
    now = datetime.now(timezone.utc)
    job = ClaimedJob(
        id=ids["comm_job"],
        user_id=ids["user"],
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=ids["version"],
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="m07-concurrency",
        lease_expires_at=now.replace(year=now.year + 1),
        started_at=now,
        enqueue_key="m07-concurrency",
    )
    output = Claims(
        claims=[
            Claim(
                claim_type="commitment",
                content="持久化新增承诺",
                excerpt="新增摘录",
                locator=CandidateLocator(),
                relation_to_existing="new",
                confidence=0.9,
                uncertainty_note="",
            )
        ]
    )
    payload = _archive(
        claim,
        new_item=ArchiveNewItemIn(
            name="来源锁押金", category="cost", nature="fact", value_type="text"
        ),
        value_text="押一付三",
    )
    engine = _worker_engine()
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    barrier = threading.Barrier(2)

    def persist_worker():
        with factory() as db:
            barrier.wait()
            result = persist_from_job(db, job, output)
            db.commit()
            return ("persist", result)

    def dispose_worker():
        with factory() as db:
            barrier.wait()
            result = dispose(db, user, claim.id, payload)
            db.commit()
            return ("dispose", result)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [
                future.result()
                for future in (pool.submit(persist_worker), pool.submit(dispose_worker))
            ]
    finally:
        engine.dispose()

    assert {name for name, _ in results} == {"persist", "dispose"}
    session.refresh(claim)
    assert claim.disposition == "archived"
    assert session.scalar(
        text("SELECT count(*) FROM extracted_claims WHERE property_id=:pid"),
        {"pid": ids["property"]},
    ) == 2
    assert session.scalar(
        text("SELECT count(*) FROM extracted_claims WHERE property_id=:pid AND disposition='pending'"),
        {"pid": ids["property"]},
    ) == 1
    assert session.scalar(
        text("SELECT count(*) FROM source_assertions WHERE origin_claim_id=:cid"),
        {"cid": claim.id},
    ) == 1


def _revision_job(session: Session, ids: dict[str, uuid.UUID]) -> tuple[uuid.UUID, uuid.UUID]:
    """Add version 2 and a succeeded job, making it the current version."""

    version_id = uuid.uuid4()
    job_id = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO communication_versions "
            "(id,record_id,version_no,content,change_type,created_by) "
            "VALUES (:id,:rid,2,'新版本','edit',:uid)"
        ),
        {"id": version_id, "rid": ids["communication"], "uid": ids["user"]},
    )
    session.execute(
        text("UPDATE communication_records SET current_version_no=2 WHERE id=:id"),
        {"id": ids["communication"]},
    )
    session.execute(
        text(
            "INSERT INTO agent_jobs "
            "(id,user_id,plan_id,task_type,target_type,target_id,status,payload,enqueue_key,finished_at) "
            "VALUES (:id,:uid,:plan,'extract_commitments','communication_version',:target,'succeeded','{}'::jsonb,:key,now())"
        ),
        {
            "id": job_id,
            "uid": ids["user"],
            "plan": ids["plan"],
            "target": version_id,
            "key": f"m07-d2-{uuid.uuid4()}",
        },
    )
    return version_id, job_id


def _new_claim(
    *,
    content: str,
    code: str = "rent_monthly",
    name: str = "月租金",
    condition: str | None = None,
) -> Claim:
    return Claim(
        claim_type="commitment",
        content=content,
        excerpt=content,
        locator=CandidateLocator(),
        relation_to_existing="new",
        confidence=0.8,
        uncertainty_note="",
        target_item_code=code,
        target_item_name=name,
        condition_label=condition,
    )


def test_source_revision_changed_content_enters_recheck(env) -> None:
    session, user, ids = env
    old_claim = _claim(
        session,
        ids,
        content="旧值",
        target_item_code="rent_monthly",
        target_item_name="月租金",
    )
    archived = dispose(
        session,
        user,
        old_claim.id,
        _archive(
            old_claim,
            new_item=ArchiveNewItemIn(
                name="月租金", category="cost", nature="fact", value_type="text"
            ),
            value_text="旧值",
        ),
    )
    session.commit()
    _version_id, job_id = _revision_job(session, ids)
    session.commit()
    new_claims = Claims(claims=[_new_claim(content="新值")])
    # Use the actual job target from the row; this helper path is intentionally
    # direct and exercises persist_from_job + M04 revision.
    job = ClaimedJob(
        id=job_id,
        user_id=ids["user"],
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=session.execute(
            text("SELECT target_id FROM agent_jobs WHERE id=:id"), {"id": job_id}
        ).scalar_one(),
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="m07-d2",
        lease_expires_at=datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1),
        started_at=datetime.now(timezone.utc),
        enqueue_key=f"m07-d2-{uuid.uuid4()}",
    )
    result = persist_from_job(session, job, new_claims)
    session.commit()
    assert result.created == 1
    item = session.get(InformationItem, archived.resulting_item_id)
    assert item is not None
    assert item.confirm_status == "recheck"
    session.refresh(old_claim)
    assert old_claim.disposition == "archived"
    assert session.scalar(
        text(
            "SELECT count(*) FROM extracted_claims "
            "WHERE agent_job_id=:jid AND disposition='pending'"
        ),
        {"jid": job_id},
    ) == 1
    assert session.scalar(
        text(
            "SELECT count(*) FROM source_assertions a "
            "JOIN information_items i ON i.baseline_assertion_id=a.id "
            "WHERE a.item_id=:iid AND a.communication_version_id=:vid"
        ),
        {"iid": item.id, "vid": old_claim.communication_version_id},
    ) == 1


def test_source_revision_same_content_does_not_recheck(env) -> None:
    session, user, ids = env
    old_claim = _claim(
        session,
        ids,
        content="旧值",
        target_item_code="rent_monthly",
        target_item_name="月租金",
    )
    archived = dispose(
        session,
        user,
        old_claim.id,
        _archive(
            old_claim,
            new_item=ArchiveNewItemIn(
                name="月租金", category="cost", nature="fact", value_type="text"
            ),
            value_text="旧值",
        ),
    )
    session.commit()
    _version_id, job_id = _revision_job(session, ids)
    session.commit()
    job = ClaimedJob(
        id=job_id,
        user_id=ids["user"],
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=session.execute(text("SELECT target_id FROM agent_jobs WHERE id=:id"), {"id": job_id}).scalar_one(),
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="m07-d2",
        lease_expires_at=datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1),
        started_at=datetime.now(timezone.utc),
        enqueue_key=f"m07-d2-{uuid.uuid4()}",
    )
    persist_from_job(session, job, Claims(claims=[_new_claim(content="旧值")]))
    session.commit()
    item = session.get(InformationItem, archived.resulting_item_id)
    assert item is not None and item.confirm_status == "confirmed"
    assert session.scalar(
        text("SELECT count(*) FROM information_history WHERE item_id=:iid AND event_type='recheck_entered'"),
        {"iid": item.id},
    ) == 0
    assert session.scalar(
        text("SELECT count(*) FROM extracted_claims WHERE agent_job_id=:jid AND disposition='pending'"),
        {"jid": job_id},
    ) == 1


def test_source_revision_excluded_item_is_skipped(env) -> None:
    session, user, ids = env
    old_claim = _claim(
        session,
        ids,
        content="旧值",
        target_item_code="rent_monthly",
        target_item_name="月租金",
    )
    archived = dispose(
        session,
        user,
        old_claim.id,
        _archive(
            old_claim,
            new_item=ArchiveNewItemIn(
                name="月租金", category="cost", nature="fact", value_type="text"
            ),
            value_text="旧值",
        ),
    )
    session.commit()
    item = session.get(InformationItem, archived.resulting_item_id)
    assert item is not None
    exclude_item(session, user, item.id, item.version)
    session.commit()
    _version_id, job_id = _revision_job(session, ids)
    session.commit()
    job = ClaimedJob(
        id=job_id,
        user_id=ids["user"],
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=session.execute(text("SELECT target_id FROM agent_jobs WHERE id=:id"), {"id": job_id}).scalar_one(),
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="m07-d2",
        lease_expires_at=datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1),
        started_at=datetime.now(timezone.utc),
        enqueue_key=f"m07-d2-{uuid.uuid4()}",
    )
    persist_from_job(session, job, Claims(claims=[_new_claim(content="新值")]))
    session.commit()
    session.refresh(item)
    assert item.confirm_status == "excluded"
    assert session.scalar(
        text("SELECT count(*) FROM information_history WHERE item_id=:iid AND event_type='recheck_entered'"),
        {"iid": item.id},
    ) == 0


def test_source_revision_unknown_target_code_fails_closed(env) -> None:
    session, user, ids = env
    old_claim = _claim(
        session,
        ids,
        content="旧值",
        target_item_code="rent_monthly",
        target_item_name="月租金",
    )
    archived = dispose(
        session,
        user,
        old_claim.id,
        _archive(
            old_claim,
            new_item=ArchiveNewItemIn(
                name="月租金", category="cost", nature="fact", value_type="text"
            ),
            value_text="旧值",
        ),
    )
    session.commit()
    _version_id, job_id = _revision_job(session, ids)
    session.commit()
    job = ClaimedJob(
        id=job_id,
        user_id=ids["user"],
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=session.execute(text("SELECT target_id FROM agent_jobs WHERE id=:id"), {"id": job_id}).scalar_one(),
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="m07-d2",
        lease_expires_at=datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1),
        started_at=datetime.now(timezone.utc),
        enqueue_key=f"m07-d2-{uuid.uuid4()}",
    )
    persist_from_job(session, job, Claims(claims=[_new_claim(content="新值", code="wrong_code")]))
    session.commit()
    item = session.get(InformationItem, archived.resulting_item_id)
    assert item is not None
    assert item.confirm_status == "confirmed"


def test_source_revision_different_record_is_not_same_source(env) -> None:
    from app.modules.extraction.revision import reconcile_communication_revision

    session, user, ids = env
    old_claim = _claim(
        session,
        ids,
        content="旧值",
        target_item_code="rent_monthly",
        target_item_name="月租金",
    )
    archived = dispose(
        session,
        user,
        old_claim.id,
        _archive(
            old_claim,
            new_item=ArchiveNewItemIn(
                name="月租金", category="cost", nature="fact", value_type="text"
            ),
            value_text="旧值",
        ),
    )
    session.commit()
    _version_id, job_id = _revision_job(session, ids)
    session.commit()
    # A different record id has no old claims; no same-source revision may occur.
    assert reconcile_communication_revision(
        session,
        user,
        job_id=job_id,
        record_id=uuid.uuid4(),
        current_version_id=session.execute(text("SELECT target_id FROM agent_jobs WHERE id=:id"), {"id": job_id}).scalar_one(),
        new_claims=[],
    ) == 0
    item = session.get(InformationItem, archived.resulting_item_id)
    assert item is not None and item.confirm_status == "confirmed"


def test_source_revision_failure_rolls_back_claim_and_item(env, monkeypatch) -> None:
    from app.modules.extraction import revision

    session, user, ids = env
    old_claim = _claim(
        session,
        ids,
        content="旧值",
        target_item_code="rent_monthly",
        target_item_name="月租金",
    )
    archived = dispose(
        session,
        user,
        old_claim.id,
        _archive(
            old_claim,
            new_item=ArchiveNewItemIn(
                name="月租金", category="cost", nature="fact", value_type="text"
            ),
            value_text="旧值",
        ),
    )
    session.commit()
    _version_id, job_id = _revision_job(session, ids)
    session.commit()
    job = ClaimedJob(
        id=job_id,
        user_id=ids["user"],
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=session.execute(text("SELECT target_id FROM agent_jobs WHERE id=:id"), {"id": job_id}).scalar_one(),
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="m07-d2",
        lease_expires_at=datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1),
        started_at=datetime.now(timezone.utc),
        enqueue_key=f"m07-d2-{uuid.uuid4()}",
    )

    def fail(*_args, **_kwargs):
        raise RuntimeError("M04 revision failed")

    monkeypatch.setattr(revision, "apply_source_revision", fail)
    with pytest.raises(RuntimeError):
        persist_from_job(session, job, Claims(claims=[_new_claim(content="新值")]))
    session.rollback()
    item = session.get(InformationItem, archived.resulting_item_id)
    assert item is not None and item.confirm_status == "confirmed"
    assert session.scalar(
        text("SELECT count(*) FROM extracted_claims WHERE agent_job_id=:jid"), {"jid": job_id}
    ) == 0


def test_source_revision_same_job_concurrent_is_idempotent(env) -> None:
    session, user, ids = env
    old_claim = _claim(
        session,
        ids,
        content="旧值",
        target_item_code="rent_monthly",
        target_item_name="月租金",
    )
    archived = dispose(
        session,
        user,
        old_claim.id,
        _archive(
            old_claim,
            new_item=ArchiveNewItemIn(
                name="月租金", category="cost", nature="fact", value_type="text"
            ),
            value_text="旧值",
        ),
    )
    session.commit()
    _version_id, job_id = _revision_job(session, ids)
    session.commit()
    job = ClaimedJob(
        id=job_id,
        user_id=ids["user"],
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=session.execute(text("SELECT target_id FROM agent_jobs WHERE id=:id"), {"id": job_id}).scalar_one(),
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="m07-d2",
        lease_expires_at=datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1),
        started_at=datetime.now(timezone.utc),
        enqueue_key=f"m07-d2-{uuid.uuid4()}",
    )
    claims = Claims(claims=[_new_claim(content="新值")])
    engine = _worker_engine()
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    barrier = threading.Barrier(2)

    def worker():
        with factory() as db:
            barrier.wait()
            persist_from_job(db, job, claims)
            db.commit()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            [future.result() for future in (pool.submit(worker), pool.submit(worker))]
    finally:
        engine.dispose()
    item = session.get(InformationItem, archived.resulting_item_id)
    assert item is not None and item.confirm_status == "recheck"
    assert session.scalar(
        text("SELECT count(*) FROM extracted_claims WHERE agent_job_id=:jid"), {"jid": job_id}
    ) == 1
    assert session.scalar(
        text("SELECT count(*) FROM information_history WHERE item_id=:iid AND event_type='recheck_entered'"),
        {"iid": item.id},
    ) == 1


def test_source_revision_number_item_requires_typed_value(env) -> None:
    session, user, ids = env
    old_claim = _claim(
        session,
        ids,
        content="4500",
        target_item_code="rent_monthly",
        target_item_name="月租金",
    )
    payload = ArchiveDisposeIn(
        action="archive",
        target_item_id=None,
        new_item=ArchiveNewItemIn(
            name="月租金", category="cost", nature="fact", value_type="number"
        ),
        value=ArchiveValueIn(value_number=4500),
    )
    archived = dispose(session, user, old_claim.id, payload)
    session.commit()
    _version_id, job_id = _revision_job(session, ids)
    session.commit()
    job = ClaimedJob(
        id=job_id,
        user_id=ids["user"],
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=session.execute(text("SELECT target_id FROM agent_jobs WHERE id=:id"), {"id": job_id}).scalar_one(),
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="m07-d2",
        lease_expires_at=datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1),
        started_at=datetime.now(timezone.utc),
        enqueue_key=f"m07-d2-{uuid.uuid4()}",
    )
    persist_from_job(session, job, Claims(claims=[_new_claim(content="4600")]))
    session.commit()
    item = session.get(InformationItem, archived.resulting_item_id)
    assert item is not None
    assert item.confirm_status == "confirmed"
    assert item.value_num is not None


def test_source_revision_historical_job_does_not_trigger(env) -> None:
    session, user, ids = env
    old_claim = _claim(
        session,
        ids,
        content="旧值",
        target_item_code="rent_monthly",
        target_item_name="月租金",
    )
    archived = dispose(
        session,
        user,
        old_claim.id,
        _archive(
            old_claim,
            new_item=ArchiveNewItemIn(
                name="月租金", category="cost", nature="fact", value_type="text"
            ),
            value_text="旧值",
        ),
    )
    session.commit()
    _version_id, current_job_id = _revision_job(session, ids)
    session.commit()
    old_job_id = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO agent_jobs "
            "(id,user_id,plan_id,task_type,target_type,target_id,status,payload,enqueue_key,finished_at) "
            "VALUES (:id,:uid,:plan,'extract_commitments','communication_version',:target,'succeeded','{}'::jsonb,:key,now())"
        ),
        {
            "id": old_job_id,
            "uid": ids["user"],
            "plan": ids["plan"],
            "target": ids["version"],
            "key": f"m07-d2-historical-{uuid.uuid4()}",
        },
    )
    session.commit()
    job = ClaimedJob(
        id=old_job_id,
        user_id=ids["user"],
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=ids["version"],
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="m07-d2",
        lease_expires_at=datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1),
        started_at=datetime.now(timezone.utc),
        enqueue_key=f"m07-d2-historical-{uuid.uuid4()}",
    )
    persist_from_job(session, job, Claims(claims=[_new_claim(content="不应触发")]))
    session.commit()
    item = session.get(InformationItem, archived.resulting_item_id)
    assert item is not None
    assert item.confirm_status == "confirmed"


def test_source_revision_other_target_does_not_recheck(env) -> None:
    session, user, ids = env
    old_claim = _claim(
        session,
        ids,
        content="旧值",
        target_item_code="rent_monthly",
        target_item_name="月租金",
    )
    archived = dispose(
        session,
        user,
        old_claim.id,
        _archive(
            old_claim,
            new_item=ArchiveNewItemIn(
                name="月租金", category="cost", nature="fact", value_type="text"
            ),
            value_text="旧值",
        ),
    )
    session.commit()
    _version_id, job_id = _revision_job(session, ids)
    session.commit()
    job = ClaimedJob(
        id=job_id,
        user_id=ids["user"],
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=session.execute(text("SELECT target_id FROM agent_jobs WHERE id=:id"), {"id": job_id}).scalar_one(),
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="m07-d2",
        lease_expires_at=datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1),
        started_at=datetime.now(timezone.utc),
        enqueue_key=f"m07-d2-{uuid.uuid4()}",
    )
    persist_from_job(
        session,
        job,
        Claims(claims=[_new_claim(content="押金 1000", code="deposit", name="押金")]),
    )
    session.commit()
    item = session.get(InformationItem, archived.resulting_item_id)
    assert item is not None and item.confirm_status == "confirmed"
    assert session.scalar(
        text("SELECT count(*) FROM information_history WHERE item_id=:iid AND event_type='recheck_entered'"),
        {"iid": item.id},
    ) == 0
    assert session.scalar(
        text("SELECT count(*) FROM extracted_claims WHERE agent_job_id=:jid AND disposition='pending'"),
        {"jid": job_id},
    ) == 1


def test_source_revision_incomplete_output_does_not_recheck(env) -> None:
    session, user, ids = env
    old_claim = _claim(
        session,
        ids,
        content="旧值",
        target_item_code="rent_monthly",
        target_item_name="月租金",
    )
    archived = dispose(
        session,
        user,
        old_claim.id,
        _archive(
            old_claim,
            new_item=ArchiveNewItemIn(
                name="月租金", category="cost", nature="fact", value_type="text"
            ),
            value_text="旧值",
        ),
    )
    session.commit()
    _version_id, job_id = _revision_job(session, ids)
    session.commit()
    job = ClaimedJob(
        id=job_id,
        user_id=ids["user"],
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=session.execute(text("SELECT target_id FROM agent_jobs WHERE id=:id"), {"id": job_id}).scalar_one(),
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="m07-d2",
        lease_expires_at=datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1),
        started_at=datetime.now(timezone.utc),
        enqueue_key=f"m07-d2-{uuid.uuid4()}",
    )
    persist_from_job(
        session,
        job,
        Claims(claims=[_new_claim(content="新值", code=None, name=None)]),
    )
    session.commit()
    item = session.get(InformationItem, archived.resulting_item_id)
    assert item is not None and item.confirm_status == "confirmed"
    assert session.scalar(
        text("SELECT count(*) FROM information_history WHERE item_id=:iid AND event_type='recheck_entered'"),
        {"iid": item.id},
    ) == 0


def test_source_revision_missing_claim_does_not_recheck(env) -> None:
    session, user, ids = env
    old_claim = _claim(
        session,
        ids,
        content="旧值",
        target_item_code="rent_monthly",
        target_item_name="月租金",
    )
    archived = dispose(
        session,
        user,
        old_claim.id,
        _archive(
            old_claim,
            new_item=ArchiveNewItemIn(
                name="月租金", category="cost", nature="fact", value_type="text"
            ),
            value_text="旧值",
        ),
    )
    session.commit()
    _version_id, job_id = _revision_job(session, ids)
    session.commit()
    job = ClaimedJob(
        id=job_id,
        user_id=ids["user"],
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=session.execute(text("SELECT target_id FROM agent_jobs WHERE id=:id"), {"id": job_id}).scalar_one(),
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="m07-d2",
        lease_expires_at=datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1),
        started_at=datetime.now(timezone.utc),
        enqueue_key=f"m07-d2-{uuid.uuid4()}",
    )
    persist_from_job(session, job, Claims(claims=[]))
    session.commit()
    persist_from_job(session, job, Claims(claims=[]))
    session.commit()
    item = session.get(InformationItem, archived.resulting_item_id)
    assert item is not None and item.confirm_status == "confirmed"
    session.refresh(old_claim)
    assert old_claim.disposition == "archived"
    assert session.scalar(
        text("SELECT count(*) FROM information_history WHERE item_id=:iid AND event_type='recheck_entered'"),
        {"iid": item.id},
    ) == 0
