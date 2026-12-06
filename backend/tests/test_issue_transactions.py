"""M09 layer-2 transaction tests against the real database."""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.modules.issue import repo, service
from app.modules.issue.schemas import IssueCreate, IssueStatus, IssueUpdate, LinkCreate, LogCreate
from app.modules.planning import service as planning_service
from app.modules.planning.schemas import PlanCreate
from app.modules.property import service as property_service
from app.modules.property.schemas import PropertyCreate
from app.shared.errors import AppError
from tests import _m09_support as support


@pytest.fixture(scope="module", autouse=True)
def _tables():
    support.verify_m09_tables()
    yield


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _fixture(db, user):
    support.provision_user(user)
    plan = planning_service.create_plan(db, user.id, PlanCreate(name="m06m09-plan"))
    prop = property_service.create_property(
        db, plan,
        PropertyCreate(name="m06m09-房源", source_channel=None, source_url=None, note=None),
    )
    return plan, prop


def _issue(db, user, prop, title="问题"):
    return service.create_issue(db, user.id, prop.id, IssueCreate(title=title, description=None))


def test_status_transition_mirrors_timestamps_and_logs():
    user = support.new_user()
    with support.db_session() as db:
        _plan, prop = _fixture(db, user)
        issue = _issue(db, user, prop)
        assert issue.status == "tracking"
        assert repo.count_open(db, prop.id) == 1

        resolved = service.update_status(
            db, issue.id, user.id, IssueUpdate(status=IssueStatus.RESOLVED)
        )
        assert resolved.status == "resolved"
        assert resolved.resolved_at is not None
        assert resolved.closed_at is None
        assert repo.count_open(db, prop.id) == 0
        assert len(repo.list_logs(db, issue.id)) == 1

        reopened = service.update_status(
            db, issue.id, user.id, IssueUpdate(status=IssueStatus.TRACKING)
        )
        assert reopened.resolved_at is None
        assert repo.count_open(db, prop.id) == 1
        db.commit()


def test_update_status_refreshes_a_preloaded_issue_before_transition():
    user = support.new_user()
    with support.db_session() as first, support.db_session() as second:
        _plan, prop = _fixture(first, user)
        issue = _issue(first, user, prop)
        first.commit()
        preloaded = repo.get_owned_issue(second, issue.id, user.id)
        assert preloaded is not None and preloaded.status == "tracking"

        service.update_status(
            first, issue.id, user.id, IssueUpdate(status=IssueStatus.RESOLVED)
        )
        first.commit()

        with pytest.raises(AppError) as caught:
            service.update_status(
                second, issue.id, user.id, IssueUpdate(status=IssueStatus.CLOSED_UNRESOLVED)
            )
        second.rollback()
        assert caught.value.code == "STATE_ILLEGAL"
        with support.db_session() as check:
            assert check.execute(
                text("SELECT status FROM issues WHERE id=:id"), {"id": issue.id}
            ).scalar_one() == "resolved"


def test_resolved_to_closed_unresolved_is_rejected():
    user = support.new_user()
    with support.db_session() as db:
        _plan, prop = _fixture(db, user)
        issue = _issue(db, user, prop)
        service.update_status(db, issue.id, user.id, IssueUpdate(status=IssueStatus.RESOLVED))
        with pytest.raises(AppError) as exc:
            service.update_status(
                db, issue.id, user.id, IssueUpdate(status=IssueStatus.CLOSED_UNRESOLVED)
            )
        assert exc.value.code == "STATE_ILLEGAL"
        assert repo.list_logs(db, issue.id).__len__() == 1
        db.commit()


def test_same_status_is_noop():
    user = support.new_user()
    with support.db_session() as db:
        _plan, prop = _fixture(db, user)
        issue = _issue(db, user, prop)
        service.update_status(db, issue.id, user.id, IssueUpdate(status=IssueStatus.TRACKING))
        assert repo.list_logs(db, issue.id) == []
        db.commit()


def test_link_duplicate_and_cross_property_are_rejected():
    user = support.new_user()
    with support.db_session() as db:
        _plan, prop = _fixture(db, user)
        issue = _issue(db, user, prop)
        other_prop = property_service.create_property(
            db,
            _plan,
            PropertyCreate(name="m06m09-另一房源", source_channel=None, source_url=None, note=None),
        )
        from app.modules.archive.item_models import InformationItem

        item = InformationItem(
            property_id=prop.id,
            name="条款",
            category="租金",
            nature="事实",
            confirm_status="pending",
            value_text="值",
        )
        db.add(item)
        db.flush()
        foreign_item = InformationItem(
            property_id=other_prop.id,
            name="别家条款",
            category="租金",
            nature="事实",
            confirm_status="pending",
            value_text="值",
        )
        db.add(foreign_item)
        db.flush()

        link = service.add_link(
            db, issue.id, user.id,
            LinkCreate(target_type="information_item", target_id=item.id),
        )
        assert link.target_type == "information_item"
        with pytest.raises(AppError) as exc:
            service.add_link(
                db, issue.id, user.id,
                LinkCreate(target_type="information_item", target_id=item.id),
            )
        assert exc.value.code == "STATE_ILLEGAL"
        with pytest.raises(AppError) as exc2:
            service.add_link(
                db, issue.id, user.id,
                LinkCreate(target_type="information_item", target_id=foreign_item.id),
            )
        assert exc2.value.code == "VALIDATION_FAILED"
        db.commit()


def test_log_is_append_only():
    user = support.new_user()
    with support.db_session() as db:
        _plan, prop = _fixture(db, user)
        issue = _issue(db, user, prop)
        service.append_log(db, issue.id, user.id, LogCreate(content="第一条"))
        service.append_log(db, issue.id, user.id, LogCreate(content="第二条"))
        logs = repo.list_logs(db, issue.id)
        assert [row.content for row in logs] == ["第一条", "第二条"]
        db.commit()


def test_link_target_error_codes_follow_error_code_v1():
    """NOT_FOUND for absent target, OVERREACH for another user's target."""
    user = support.new_user()
    other_user = support.new_user()
    with support.db_session() as db:
        _plan, prop = _fixture(db, user)
        issue = _issue(db, user, prop)

        with pytest.raises(AppError) as missing:
            service.add_link(
                db, issue.id, user.id,
                LinkCreate(target_type="information_item", target_id=uuid.uuid4()),
            )
        assert missing.value.code == "NOT_FOUND"

        support.provision_user(other_user)
        other_plan = planning_service.create_plan(
            db, other_user.id, PlanCreate(name="m06m09-other-plan")
        )
        other_prop = property_service.create_property(
            db,
            other_plan,
            PropertyCreate(name="m06m09-other-房源", source_channel=None, source_url=None, note=None),
        )
        from app.modules.archive.item_models import InformationItem

        foreign_item = InformationItem(
            property_id=other_prop.id,
            name="他人条款",
            category="租金",
            nature="事实",
            confirm_status="pending",
            value_text="值",
        )
        db.add(foreign_item)
        db.flush()

        with pytest.raises(AppError) as foreign:
            service.add_link(
                db, issue.id, user.id,
                LinkCreate(target_type="information_item", target_id=foreign_item.id),
            )
        assert foreign.value.code == "OVERREACH"
        db.commit()


def test_issue_logs_append_only_trigger_on_real_0007_table():
    """0007 installs a real BEFORE UPDATE OR DELETE trigger on issue_logs."""
    user = support.new_user()
    with support.db_session() as db:
        _plan, prop = _fixture(db, user)
        issue = _issue(db, user, prop)
        log = service.append_log(db, issue.id, user.id, LogCreate(content="不可篡改"))
        db.commit()

    with support.db_session() as db:
        with pytest.raises((DBAPIError, IntegrityError)):
            db.execute(
                text("UPDATE issue_logs SET content='篡改' WHERE id=:id"),
                {"id": log.id},
            )
        db.rollback()
        with pytest.raises((DBAPIError, IntegrityError)):
            db.execute(
                text("DELETE FROM issue_logs WHERE id=:id"),
                {"id": log.id},
            )
        db.rollback()


def test_property_open_issue_count_uses_m09_definition():
    """M03's derived open_issue_count must read M09's 'tracking' definition.

    M03 spec §9 and M09 spec §9 both say 未处理 == status 'tracking' only, so
    resolved / closed_unresolved must not be counted.
    """
    user = support.new_user()
    with support.db_session() as db:
        _plan, prop = _fixture(db, user)
        assert property_service.derived_counts(db, prop)[2] == 0

        still_open = _issue(db, user, prop, title="未处理")
        to_resolve = _issue(db, user, prop, title="稍后解决")
        assert property_service.derived_counts(db, prop)[2] == 2

        service.update_status(
            db, to_resolve.id, user.id, IssueUpdate(status=IssueStatus.RESOLVED)
        )
        assert property_service.derived_counts(db, prop)[2] == 1

        service.update_status(
            db, still_open.id, user.id, IssueUpdate(status=IssueStatus.CLOSED_UNRESOLVED)
        )
        assert property_service.derived_counts(db, prop)[2] == 0
        db.commit()
