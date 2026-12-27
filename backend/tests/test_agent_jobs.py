"""Agent-1 queue checks against the local PostgreSQL database."""

import dataclasses
import os
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import Settings
from app.db.session import create_db_engine, create_session_factory
from app.modules.agent.jobs import (
    ClaimedJob,
    claim,
    clear_handlers,
    complete,
    enqueue,
    fail,
    get_handler,
    load_job_payload,
    reap_expired,
    register_handler,
    registered_task_types,
    renew_if_due,
    renew_lease,
)
from app.modules.agent.cleanup import make_cleanup_handler
from app.modules.identity.models import User
from app.worker_main import describe_worker, run_agent_iteration, run_iteration
from _ai_auth_support import TEST_GENERATION, active_scope, authorize_job
from test_cleanup_handler import FakeStorage

_T0 = datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)
_TYPES = ("extract_material",)
_CLEANUP = ("cleanup_material_file",)
_LEASE = timedelta(minutes=5)


@pytest.fixture
def db() -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(os.environ["DATABASE_URL"])
    factory = create_session_factory(engine)
    _purge(factory)
    try:
        yield factory
    finally:
        _purge(factory)
        engine.dispose()


def test_one_active_extract_job_per_material_is_enforced_by_0017(
    db: sessionmaker[Session],
) -> None:
    user_id = _user(db)
    material_id = uuid.uuid4()
    with _tx(db) as session:
        first = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=material_id,
            user_id=user_id,
            enqueue_key="active-first",
            payload={},
        )
    with pytest.raises(IntegrityError):
        with _tx(db) as session:
            enqueue(
                session,
                task_type="extract_material",
                target_type="material",
                target_id=material_id,
                user_id=user_id,
                enqueue_key="active-second",
                payload={},
            )

    # A different material has its own active slot.
    with _tx(db) as session:
        other = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=uuid.uuid4(),
            user_id=user_id,
            enqueue_key="active-other",
            payload={},
        )
    assert other.replayed is False

    with _tx(db) as session:
        session.execute(
            text(
                "UPDATE agent_jobs SET status='succeeded', finished_at=now() WHERE id=:id"
            ),
            {"id": first.id},
        )
    with _tx(db) as session:
        later = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=material_id,
            user_id=user_id,
            enqueue_key="active-later",
            payload={},
        )
    assert later.replayed is False
    assert later.id != first.id


def test_duplicate_enqueue_returns_the_same_job(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    with _tx(db) as session:
        first = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=uuid.uuid4(),
            user_id=user_id,
            enqueue_key="same",
            payload={"n": 1},
        )
    with _tx(db) as session:
        second = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=uuid.uuid4(),
            user_id=user_id,
            enqueue_key="same",
            payload={"n": 2},
        )
    assert first.replayed is False
    assert second.replayed is True
    assert second.id == first.id
    assert second.plan_id is None
    assert _count(db, user_id, "same") == 1
    assert _payload(db, first.id) == {"n": 1}


def test_enqueue_key_is_scoped_to_the_user(db: sessionmaker[Session]) -> None:
    first_user = _user(db)
    second_user = _user(db)
    with _tx(db) as session:
        first = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=uuid.uuid4(),
            user_id=first_user,
            enqueue_key="shared",
            payload={},
        )
    with _tx(db) as session:
        second = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=uuid.uuid4(),
            user_id=second_user,
            enqueue_key="shared",
            payload={},
        )
    assert first.replayed is False
    assert second.replayed is False
    assert first.id != second.id
    assert _count(db, first_user, "shared") == 1
    assert _count(db, second_user, "shared") == 1


def test_concurrent_enqueue_inserts_one_row(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    start = threading.Barrier(2)
    found: list[tuple[uuid.UUID, bool]] = []
    errors: list[BaseException] = []

    def add(marker: int) -> None:
        session = db()
        try:
            start.wait(5)
            result = enqueue(
                session,
                task_type="extract_material",
                target_type="material",
                target_id=uuid.uuid4(),
                user_id=user_id,
                enqueue_key="race",
                payload={"marker": marker},
            )
            session.commit()
            found.append((result.id, result.replayed))
        except BaseException as exc:
            session.rollback()
            errors.append(exc)
        finally:
            session.close()

    threads = [threading.Thread(target=add, args=(marker,)) for marker in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(found) == 2
    assert found[0][0] == found[1][0]
    assert sorted(item[1] for item in found) == [False, True]
    assert _count(db, user_id, "race") == 1


def test_two_workers_claim_each_job_once(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    created = [_add(db, user_id, f"batch-{index}") for index in range(4)]
    _guard(db)
    start = threading.Barrier(2)
    claimed: list[uuid.UUID] = []
    errors: list[BaseException] = []

    def take(worker_id: str) -> None:
        start.wait(5)
        for _ in range(len(created) + 2):
            session = db()
            try:
                job = claim(session, worker_id, _TYPES, _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
                session.commit()
            except BaseException as exc:
                session.rollback()
                errors.append(exc)
                return
            finally:
                session.close()
            if job is None:
                return
            claimed.append(job.id)

    threads = [threading.Thread(target=take, args=(f"worker-{index}",)) for index in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert sorted(claimed) == sorted(created)
    assert len(claimed) == len(set(claimed))


def test_one_job_is_not_claimed_twice(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "once")
    _guard(db)
    start = threading.Barrier(2)
    winners: list[str] = []
    errors: list[BaseException] = []

    def take(worker_id: str) -> None:
        session = db()
        try:
            start.wait(5)
            job = claim(session, worker_id, _TYPES, _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
            session.commit()
            if job is not None:
                winners.append(worker_id)
        except BaseException as exc:
            session.rollback()
            errors.append(exc)
        finally:
            session.close()

    threads = [threading.Thread(target=take, args=(f"worker-{index}",)) for index in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(winners) == 1
    row = _read(db, job_id)
    assert row["status"] == "running"
    assert row["attempt"] == 1
    assert row["worker_id"] == winners[0]
    with _tx(db) as session:
        assert claim(session, "worker-3", _TYPES, _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION) is None


def test_unregistered_task_type_is_not_claimed(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "other", task_type="cleanup_material_file")
    _guard(db)
    with _tx(db) as session:
        assert claim(session, "worker-a", (), _T0) is None
        assert claim(session, "worker-a", _TYPES, _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION) is None
    row = _read(db, job_id)
    assert row["status"] == "queued"
    assert row["worker_id"] is None
    assert row["attempt"] == 0


def test_claim_sets_a_five_minute_lease(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "lease")
    _guard(db)
    with _tx(db) as session:
        claimed = claim(session, "worker-a", _TYPES, _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
        assert claimed is not None
        assert claimed.attempt == 1
        assert claimed.worker_id == "worker-a"
        assert _at(claimed.lease_expires_at) == _T0 + _LEASE
        assert _at(claimed.started_at) == _T0
    row = _read(db, job_id)
    assert row["status"] == "running"
    assert _at(row["lease_expires_at"]) == _T0 + _LEASE
    assert row["plan_id"] is None


def test_lease_renews_after_two_minutes_and_then_every_minute(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "renew")
    _guard(db)
    with _tx(db) as session:
        claimed = claim(session, "worker-a", _TYPES, _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    assert claimed is not None
    with _tx(db) as session:
        early = _T0 + timedelta(minutes=2) - timedelta(seconds=1)
        assert renew_if_due(session, job_id, "worker-a", claimed.started_at, early, None) is None
    assert _at(_read(db, job_id)["lease_expires_at"]) == _T0 + _LEASE

    first_due = _T0 + timedelta(minutes=2)
    with _tx(db) as session:
        renewed = renew_if_due(session, job_id, "worker-a", claimed.started_at, first_due, None)
        assert renewed == first_due
    assert _at(_read(db, job_id)["lease_expires_at"]) == first_due + _LEASE

    with _tx(db) as session:
        assert (
            renew_if_due(
                session,
                job_id,
                "worker-a",
                claimed.started_at,
                first_due + timedelta(seconds=59),
                first_due,
            )
            is None
        )
    assert _at(_read(db, job_id)["lease_expires_at"]) == first_due + _LEASE

    second_due = first_due + timedelta(seconds=60)
    with _tx(db) as session:
        renewed = renew_if_due(session, job_id, "worker-a", claimed.started_at, second_due, first_due)
        assert renewed == second_due
    assert _at(_read(db, job_id)["lease_expires_at"]) == second_due + _LEASE


def test_expired_lease_is_requeued_and_claimed_again(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "expire")
    _guard(db)
    with _tx(db) as session:
        first = claim(session, "worker-a", _TYPES, _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    assert first is not None and first.attempt == 1
    later = _T0 + _LEASE + timedelta(seconds=1)
    with _tx(db) as session:
        failed, requeued = reap_expired(session, later)
    assert (failed, requeued) == (0, 1)
    row = _read(db, job_id)
    assert row["status"] == "queued"
    assert row["attempt"] == 1
    assert row["worker_id"] is None
    assert row["lease_expires_at"] is None
    _guard(db)
    with _tx(db) as session:
        second = claim(session, "worker-b", _TYPES, later, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    assert second is not None
    assert second.id == job_id
    assert second.attempt == 2
    assert second.worker_id == "worker-b"
    assert _at(second.lease_expires_at) == later + _LEASE


def test_exhausted_attempts_fail_on_reap(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "exhaust")
    _guard(db)
    now = _T0
    for expected in (1, 2, 3):
        with _tx(db) as session:
            claimed = claim(session, "worker-a", _TYPES, now, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
        assert claimed is not None and claimed.attempt == expected
        now = _at(claimed.lease_expires_at) + timedelta(seconds=1)
        with _tx(db) as session:
            reap_expired(session, now)
    row = _read(db, job_id)
    assert row["status"] == "failed"
    assert row["attempt"] == 3
    assert row["last_error"] == "lease expired"
    assert row["error_code"] is None
    assert row["finished_at"] is not None
    assert row["worker_id"] is None
    with _tx(db) as session:
        assert claim(session, "worker-b", _TYPES, now + timedelta(hours=1), authorized_user_id=user_id, authorization_generation=TEST_GENERATION) is None


def test_claim_and_complete_clear_previous_retry_error_fields(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "retry-clean")
    with _tx(db) as session:
        claimed = claim(session, "worker-a", _TYPES, _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
        assert claimed is not None
        assert fail(session, job_id, "worker-a", "timeout", "attempt one", _T0) is True
    retry_at = _T0 + timedelta(seconds=30)
    row = _read(db, job_id)
    assert row is not None
    assert row["status"] == "queued"
    assert row["error_code"] == "timeout"
    assert row["last_error"] == "attempt one"
    assert row["next_attempt_at"] is not None

    with _tx(db) as session:
        retried = claim(session, "worker-b", _TYPES, retry_at, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
        assert retried is not None
    row = _read(db, job_id)
    assert row is not None
    assert row["status"] == "running"
    assert row["error_code"] is None
    assert row["last_error"] is None
    assert row["next_attempt_at"] is None
    assert row["finished_at"] is None

    with _tx(db) as session:
        assert complete(session, job_id, "worker-b", retry_at) is True
    row = _read(db, job_id)
    assert row is not None
    assert row["status"] == "succeeded"
    assert row["error_code"] is None
    assert row["last_error"] is None
    assert row["next_attempt_at"] is None
    assert row["finished_at"] is not None


def test_retry_backoff_is_thirty_then_sixty_then_failed(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "backoff")
    _guard(db)
    with _tx(db) as session:
        claim(session, "worker-a", _TYPES, _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    with _tx(db) as session:
        assert fail(session, job_id, "worker-a", "UPSTREAM", "first", _T0) is True
    row = _read(db, job_id)
    assert row["status"] == "queued"
    assert row["attempt"] == 1
    assert _at(row["next_attempt_at"]) == _T0 + timedelta(seconds=30)
    assert row["error_code"] == "UPSTREAM"
    assert row["last_error"] == "first"
    with _tx(db) as session:
        assert claim(session, "worker-a", _TYPES, _T0 + timedelta(seconds=29), authorized_user_id=user_id, authorization_generation=TEST_GENERATION) is None
    second_at = _T0 + timedelta(seconds=30)
    with _tx(db) as session:
        claimed = claim(session, "worker-a", _TYPES, second_at, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    assert claimed is not None and claimed.attempt == 2
    with _tx(db) as session:
        assert fail(session, job_id, "worker-a", "UPSTREAM", "second", second_at) is True
    row = _read(db, job_id)
    assert row["status"] == "queued"
    assert _at(row["next_attempt_at"]) == second_at + timedelta(seconds=60)
    with _tx(db) as session:
        assert claim(session, "worker-a", _TYPES, second_at + timedelta(seconds=59), authorized_user_id=user_id, authorization_generation=TEST_GENERATION) is None
    third_at = second_at + timedelta(seconds=60)
    with _tx(db) as session:
        claimed = claim(session, "worker-a", _TYPES, third_at, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    assert claimed is not None and claimed.attempt == 3
    with _tx(db) as session:
        assert fail(session, job_id, "worker-a", "UPSTREAM", "third", third_at) is True
    row = _read(db, job_id)
    assert row["status"] == "failed"
    assert row["attempt"] == 3
    assert row["error_code"] == "UPSTREAM"
    assert row["last_error"] == "third"
    assert _at(row["finished_at"]) == third_at
    assert row["next_attempt_at"] is None
    with _tx(db) as session:
        assert claim(session, "worker-b", _TYPES, third_at + timedelta(days=1), authorized_user_id=user_id, authorization_generation=TEST_GENERATION) is None


def test_cleanup_failures_back_off_then_need_manual(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "cleanup-fail", task_type="cleanup_material_file")
    _guard(db)
    with _tx(db) as session:
        claimed = claim(session, "worker-a", _CLEANUP, _T0)
    assert claimed is not None and claimed.attempt == 1
    with _tx(db) as session:
        assert fail(session, job_id, "worker-a", "STORAGE", "first", _T0) is True
    row = _read(db, job_id)
    assert row is not None
    assert row["status"] == "queued"
    assert row["attempt"] == 1
    assert _at(row["next_attempt_at"]) == _T0 + timedelta(seconds=30)
    assert row["error_code"] == "STORAGE"
    assert row["last_error"] == "first"
    with _tx(db) as session:
        assert claim(session, "worker-a", _CLEANUP, _T0 + timedelta(seconds=29)) is None
    second_at = _T0 + timedelta(seconds=30)
    with _tx(db) as session:
        claimed = claim(session, "worker-a", _CLEANUP, second_at)
    assert claimed is not None and claimed.attempt == 2
    with _tx(db) as session:
        assert fail(session, job_id, "worker-a", "STORAGE", "second", second_at) is True
    row = _read(db, job_id)
    assert row is not None
    assert row["status"] == "queued"
    assert row["attempt"] == 2
    assert _at(row["next_attempt_at"]) == second_at + timedelta(seconds=60)
    with _tx(db) as session:
        assert claim(session, "worker-a", _CLEANUP, second_at + timedelta(seconds=59)) is None
    third_at = second_at + timedelta(seconds=60)
    with _tx(db) as session:
        claimed = claim(session, "worker-a", _CLEANUP, third_at)
    assert claimed is not None and claimed.attempt == 3
    with _tx(db) as session:
        assert fail(session, job_id, "worker-a", "STORAGE", "third", third_at) is True
    row = _read(db, job_id)
    assert row is not None
    assert row["status"] == "needs_manual"
    assert row["attempt"] == 3
    assert row["error_code"] == "STORAGE"
    assert row["last_error"] == "third"
    assert _at(row["finished_at"]) == third_at
    assert row["worker_id"] is None
    assert row["lease_expires_at"] is None
    assert row["next_attempt_at"] is None
    with _tx(db) as session:
        assert claim(session, "worker-b", _CLEANUP, third_at + timedelta(days=1)) is None


def test_cleanup_exhausted_lease_needs_manual(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "cleanup-exhaust", task_type="cleanup_material_file")
    _guard(db)
    now = _T0
    for expected in (1, 2, 3):
        with _tx(db) as session:
            claimed = claim(session, "worker-a", _CLEANUP, now)
        assert claimed is not None and claimed.attempt == expected
        now = _at(claimed.lease_expires_at) + timedelta(seconds=1)
        with _tx(db) as session:
            reap_expired(session, now)
    row = _read(db, job_id)
    assert row is not None
    assert row["status"] == "needs_manual"
    assert row["attempt"] == 3
    assert row["last_error"] == "lease expired"
    assert row["error_code"] is None
    assert row["finished_at"] is not None
    assert row["worker_id"] is None
    assert row["lease_expires_at"] is None
    assert row["next_attempt_at"] is None
    with _tx(db) as session:
        assert claim(session, "worker-b", _CLEANUP, now + timedelta(hours=1)) is None


def test_old_worker_cannot_renew_complete_or_fail(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "fence")
    _guard(db)
    with _tx(db) as session:
        first = claim(session, "worker-a", _TYPES, _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    assert first is not None
    later = _T0 + _LEASE + timedelta(seconds=1)
    with _tx(db) as session:
        reap_expired(session, later)
    with _tx(db) as session:
        second = claim(session, "worker-b", _TYPES, later, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    assert second is not None
    due = later + timedelta(minutes=2)
    with _tx(db) as session:
        assert renew_if_due(session, job_id, "worker-a", second.started_at, due, None) is None
        assert renew_lease(session, job_id, "worker-a", due) is False
        assert complete(session, job_id, "worker-a", due) is False
        assert fail(session, job_id, "worker-a", "UPSTREAM", "stale", due) is False
    row = _read(db, job_id)
    assert row["status"] == "running"
    assert row["worker_id"] == "worker-b"
    assert row["attempt"] == 2
    assert _at(row["lease_expires_at"]) == later + _LEASE
    assert row["error_code"] is None


def test_complete_commits_with_the_caller_write(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "done")
    _guard(db)
    with _tx(db) as session:
        claim(session, "worker-a", _TYPES, _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    with _tx(db) as session:
        other = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=uuid.uuid4(),
            user_id=user_id,
            enqueue_key="sibling",
            payload={},
        )
        assert complete(session, job_id, "worker-a", _T0) is True
        assert _status(session, job_id) == "succeeded"
        assert _status(session, other.id) == "queued"
    assert _read(db, job_id)["status"] == "succeeded"
    assert _read(db, other.id)["status"] == "queued"
    assert _read(db, job_id)["finished_at"] is not None
    assert _read(db, job_id)["worker_id"] is None


def test_complete_rollback_leaves_the_job_running(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "rollback")
    _guard(db)
    with _tx(db) as session:
        claim(session, "worker-a", _TYPES, _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    session = db()
    try:
        other = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=uuid.uuid4(),
            user_id=user_id,
            enqueue_key="rolled-back",
            payload={},
        )
        assert complete(session, job_id, "worker-a", _T0) is True
        assert _status(session, job_id) == "succeeded"
        session.rollback()
    finally:
        session.close()
    row = _read(db, job_id)
    assert row["status"] == "running"
    assert row["worker_id"] == "worker-a"
    assert row["finished_at"] is None
    assert _read(db, other.id) is None


def test_illegal_transition_does_not_change_the_job(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "illegal")
    before = _read(db, job_id)
    with _tx(db) as session:
        assert complete(session, job_id, "worker-a", _T0) is False
        assert fail(session, job_id, "worker-a", "UPSTREAM", "nope", _T0) is False
        assert renew_lease(session, job_id, "worker-a", _T0) is False
    assert _snapshot(db, job_id) == _snapshot_of(before)
    _guard(db)
    with _tx(db) as session:
        claim(session, "worker-a", _TYPES, _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
    with _tx(db) as session:
        assert complete(session, job_id, "worker-a", _T0) is True
    finished_at = _read(db, job_id)["finished_at"]
    with _tx(db) as session:
        assert complete(session, job_id, "worker-a", _T0 + timedelta(minutes=1)) is False
        assert fail(session, job_id, "worker-a", "UPSTREAM", "late", _T0) is False
    row = _read(db, job_id)
    assert row["status"] == "succeeded"
    assert row["finished_at"] == finished_at
    assert row["error_code"] is None


def test_idle_worker_does_not_claim(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "idle")
    _guard(db)
    assert registered_task_types() == ()
    run_iteration(db, "worker-test", _T0)
    row = _read(db, job_id)
    assert row["status"] == "queued"
    assert row["worker_id"] is None
    assert row["attempt"] == 0
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
        llm_enabled=False,
    )
    described = describe_worker(settings)
    assert "no job handlers registered" in described
    assert "llm_enabled=False" in described


def _boom(_payload: object) -> None:
    raise OSError("disk")


def _boom_agent(*_args: object, **_kwargs: object) -> None:
    raise OSError("disk")


def test_unregistered_cleanup_job_is_not_claimed(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "unregistered-cleanup", task_type="cleanup_material_file")
    _guard(db)
    run_iteration(db, "worker-a", _T0)
    row = _read(db, job_id)
    assert row is not None
    assert row["status"] == "queued"
    assert row["attempt"] == 0
    assert row["worker_id"] is None


def test_worker_runs_handler_after_the_claim_commits(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    body = {"material_id": "m-1", "storage_key": "materials/file.txt"}
    with _tx(db) as session:
        result = enqueue(
            session,
            task_type="cleanup_material_file",
            target_type="material",
            target_id=uuid.uuid4(),
            user_id=user_id,
            enqueue_key="worker-payload",
            payload=body,
        )
    _guard(db)
    seen: dict[str, object] = {}

    def handle(payload: object) -> None:
        row = _read(db, result.id)
        assert row is not None
        seen["during"] = (row["status"], row["attempt"], payload)

    register_handler("cleanup_material_file", handle)
    run_iteration(db, "worker-a", _T0)
    assert seen["during"] == ("running", 1, body)
    row = _read(db, result.id)
    assert row is not None
    assert row["status"] == "succeeded"
    assert row["worker_id"] is None
    assert row["lease_expires_at"] is None


def test_worker_blank_cleanup_key_succeeds_without_delete(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "blank-key", task_type="cleanup_material_file")
    _guard(db)
    storage = FakeStorage()
    register_handler("cleanup_material_file", make_cleanup_handler(storage))
    run_iteration(db, "worker-a", _T0)
    assert storage.deleted == []
    row = _read(db, job_id)
    assert row is not None
    assert row["status"] == "succeeded"


def test_worker_requeues_a_failed_cleanup(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "cleanup-retry", task_type="cleanup_material_file")
    _guard(db)
    register_handler("cleanup_material_file", _boom)
    run_iteration(db, "worker-a", _T0)
    row = _read(db, job_id)
    assert row is not None
    assert row["status"] == "queued"
    assert row["attempt"] == 1
    assert _at(row["next_attempt_at"]) == _T0 + timedelta(seconds=30)
    assert row["error_code"] == "handler_error"
    assert row["last_error"] == "OSError"
    assert row["worker_id"] is None


def test_worker_third_cleanup_failure_needs_manual(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "cleanup-third", task_type="cleanup_material_file")
    _guard(db)
    register_handler("cleanup_material_file", _boom)
    now = _T0
    row: dict[str, object] | None = None
    for _ in range(3):
        run_iteration(db, "worker-a", now)
        row = _read(db, job_id)
        assert row is not None
        if row["status"] == "queued":
            now = _at(row["next_attempt_at"])
    assert row is not None
    assert row["status"] == "needs_manual"
    assert row["attempt"] == 3
    assert row["finished_at"] is not None
    assert row["worker_id"] is None
    assert row["lease_expires_at"] is None
    assert row["next_attempt_at"] is None
    run_iteration(db, "worker-b", now + timedelta(days=1))
    again = _read(db, job_id)
    assert again is not None
    assert again["status"] == "needs_manual"
    assert again["attempt"] == 3


def test_worker_third_extract_failure_stays_failed(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "extract-third")
    _guard(db)
    register_handler("extract_material", _boom_agent)
    now = _T0
    row: dict[str, object] | None = None
    for _ in range(3):
        run_agent_iteration(
            db,
            "worker-a",
            now,
            source_text="",
            callback=lambda *_args: None,
            task_types=("extract_material",),
            clock=lambda: now,
            authorized_user_id=user_id,
            authorization_generation=TEST_GENERATION,
        )
        row = _read(db, job_id)
        assert row is not None
        if row["status"] == "queued":
            now = _at(row["next_attempt_at"])
    assert row is not None
    assert row["status"] == "failed"
    assert row["attempt"] == 3


def test_worker_missing_handler_does_not_consume_the_attempt(
    db: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "missing-handler", task_type="cleanup_material_file")
    _guard(db)
    register_handler("cleanup_material_file", _remember)
    monkeypatch.setattr("app.worker_main.get_handler", lambda _task_type: None)
    run_iteration(db, "worker-a", _T0)
    row = _read(db, job_id)
    assert row is not None
    assert row["status"] == "queued"
    assert row["attempt"] == 0
    assert row["worker_id"] is None


def test_worker_payload_error_leaves_the_job_queued(
    db: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "payload-error", task_type="cleanup_material_file")
    _guard(db)
    register_handler("cleanup_material_file", _remember)

    def explode(_session: object, _job_id: object) -> dict[str, object]:
        raise RuntimeError("job payload was not found")

    monkeypatch.setattr("app.worker_main.load_job_payload", explode)
    run_iteration(db, "worker-a", _T0)
    row = _read(db, job_id)
    assert row is not None
    assert row["status"] == "queued"
    assert row["attempt"] == 0


def test_worker_complete_respects_worker_id_fence(db: sessionmaker[Session]) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "worker-fence", task_type="cleanup_material_file")
    _guard(db)

    def steal(_payload: object) -> None:
        session = db()
        try:
            session.execute(
                text(
                    """
                    UPDATE agent_jobs
                    SET worker_id = 'worker-b'
                    WHERE id = :id AND status = 'running'
                    """
                ),
                {"id": job_id},
            )
            session.commit()
        finally:
            session.close()

    register_handler("cleanup_material_file", steal)
    run_iteration(db, "worker-a", _T0)
    row = _read(db, job_id)
    assert row is not None
    assert row["status"] == "running"
    assert row["worker_id"] == "worker-b"
    assert row["attempt"] == 1
    assert row["finished_at"] is None
    assert row["error_code"] is None


def _remember(_payload: object) -> None:
    return None


def _cleanup(_payload: object) -> None:
    return None


def test_handler_registry_tracks_registration_and_clears() -> None:
    register_handler("extract_material", _remember)
    register_handler("cleanup_material_file", _cleanup)
    assert get_handler("extract_material") is _remember
    assert get_handler("cleanup_material_file") is _cleanup
    assert get_handler("organize_observation") is None
    assert registered_task_types() == ("extract_material", "cleanup_material_file")
    clear_handlers()
    assert registered_task_types() == ()
    assert get_handler("extract_material") is None
    assert get_handler("cleanup_material_file") is None


def test_claimed_job_structure_has_no_payload() -> None:
    assert [field.name for field in dataclasses.fields(ClaimedJob)] == [
        "id",
        "user_id",
        "task_type",
        "target_type",
        "target_id",
        "status",
        "attempt",
        "max_attempts",
        "worker_id",
        "lease_expires_at",
        "started_at",
        "enqueue_key",
        "authorized_at",
        "authorized_by",
        "authorization_fingerprint",
        "authorization_generation",
    ]


def test_clear_handlers_prevents_claiming_a_previously_registered_type(
    db: sessionmaker[Session],
) -> None:
    user_id = _user(db)
    job_id = _add(db, user_id, "cleared-type")
    _guard(db)
    register_handler("extract_material", _remember)
    clear_handlers()
    with _tx(db) as session:
        assert claim(session, "worker-a", registered_task_types(), _T0) is None
    row = _read(db, job_id)
    assert row is not None
    assert row["status"] == "queued"
    assert row["attempt"] == 0
    assert row["worker_id"] is None


def test_load_job_payload_reads_the_enqueued_body_before_commit(
    db: sessionmaker[Session],
) -> None:
    user_id = _user(db)
    _guard(db)
    body = {"material_id": "m-1", "storage_key": "materials/file.txt"}
    with _tx(db) as session:
        result = enqueue(
            session,
            task_type="extract_material",
            target_type="material",
            target_id=uuid.uuid4(),
            user_id=user_id,
            enqueue_key="payload-body",
            payload=body,
        )
        authorize_job(session, result.id, user_id)
    session = db()
    try:
        claimed = claim(session, "worker-a", ("extract_material",), _T0, authorized_user_id=user_id, authorization_generation=TEST_GENERATION)
        assert claimed is not None
        assert load_job_payload(session, claimed.id) == body
        session.rollback()
    finally:
        session.close()
    row = _read(db, result.id)
    assert row is not None
    assert row["status"] == "queued"
    assert row["attempt"] == 0
    with _tx(db) as session:
        with pytest.raises(RuntimeError, match="job payload was not found"):
            load_job_payload(session, uuid.uuid4())


@contextmanager
def _tx(factory: sessionmaker[Session]) -> Iterator[Session]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _user(factory: sessionmaker[Session]) -> uuid.UUID:
    user_id = uuid.uuid4()
    with _tx(factory) as session:
        session.add(
            User(
                id=user_id,
                email=f"a1-{user_id.hex}@example.com",
                password_hash="not-used",
                display_name="queue",
                role="user",
                status="active",
            )
        )
    return user_id


def _add(
    factory: sessionmaker[Session],
    user_id: uuid.UUID,
    key: str,
    task_type: str = "extract_material",
) -> uuid.UUID:
    with _tx(factory) as session:
        result = enqueue(
            session,
            task_type=task_type,
            target_type="material",
            target_id=uuid.uuid4(),
            user_id=user_id,
            enqueue_key=key,
            payload={},
        )
        if task_type != "cleanup_material_file":
            authorize_job(session, result.id, user_id)
    return result.id


def _guard(factory: sessionmaker[Session]) -> None:
    session = factory()
    try:
        foreign = session.execute(
            text(
                """
                SELECT count(*)
                FROM agent_jobs
                WHERE status IN ('queued', 'running')
                  AND user_id NOT IN (
                    SELECT id FROM users WHERE email LIKE 'a1-%@example.com'
                  )
                """
            )
        ).scalar_one()
    finally:
        session.close()
    assert foreign == 0


def _read(factory: sessionmaker[Session], job_id: uuid.UUID) -> dict[str, object] | None:
    session = factory()
    try:
        row = (
            session.execute(
                text(
                    """
                    SELECT status, attempt, max_attempts, worker_id, lease_expires_at,
                           next_attempt_at, finished_at, error_code, last_error, plan_id, started_at
                    FROM agent_jobs
                    WHERE id = :id
                    """
                ),
                {"id": job_id},
            )
            .mappings()
            .one_or_none()
        )
    finally:
        session.close()
    if row is None:
        return None
    return dict(row)


def _payload(factory: sessionmaker[Session], job_id: uuid.UUID) -> object:
    session = factory()
    try:
        return session.execute(
            text("SELECT payload FROM agent_jobs WHERE id = :id"),
            {"id": job_id},
        ).scalar_one()
    finally:
        session.close()


def _count(factory: sessionmaker[Session], user_id: uuid.UUID, key: str) -> int:
    session = factory()
    try:
        return int(
            session.execute(
                text(
                    """
                    SELECT count(*)
                    FROM agent_jobs
                    WHERE user_id = :user_id AND enqueue_key = :enqueue_key
                    """
                ),
                {"user_id": user_id, "enqueue_key": key},
            ).scalar_one()
        )
    finally:
        session.close()


def _status(session: Session, job_id: uuid.UUID) -> str:
    return str(
        session.execute(
            text("SELECT status FROM agent_jobs WHERE id = :id"),
            {"id": job_id},
        ).scalar_one()
    )


def _snapshot(factory: sessionmaker[Session], job_id: uuid.UUID) -> tuple[object, ...]:
    row = _read(factory, job_id)
    assert row is not None
    return _snapshot_of(row)


def _snapshot_of(row: dict[str, object]) -> tuple[object, ...]:
    return (
        row["status"],
        row["attempt"],
        row["worker_id"],
        row["lease_expires_at"],
        row["next_attempt_at"],
        row["finished_at"],
        row["error_code"],
        row["last_error"],
    )


def _purge(factory: sessionmaker[Session]) -> None:
    session = factory()
    try:
        session.execute(
            text(
                """
                DELETE FROM agent_jobs
                WHERE user_id IN (SELECT id FROM users WHERE email LIKE 'a1-%@example.com')
                """
            )
        )
        session.execute(text("DELETE FROM users WHERE email LIKE 'a1-%@example.com'"))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _at(value: object) -> datetime:
    assert isinstance(value, datetime)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
