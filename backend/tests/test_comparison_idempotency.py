"""CMP-07 idempotency and real-PostgreSQL concurrency tests."""

import os
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Lock, Thread

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.modules.comparison import repo, service
from app.modules.comparison import snapshot as snapshot_builder
from app.modules.comparison.schemas import ComparisonDimensionInput
from app.shared.errors import AppError
from app.shared.request_context import RequestContextMiddleware
from tests import _m10_support as support


@pytest.fixture(autouse=True)
def _cleanup():
    support.purge()
    yield
    support.purge()


def _seed(client):
    plan, properties = support.create_plan_with_properties(client)
    comparison = support.create_comparison(
        client, plan["id"], property_ids=[row["id"] for row in properties]
    )
    support.create_requirement(
        client,
        plan["id"],
        {
            "name": "预算",
            "kind": "hard",
            "dimension": "租金",
            "operator": "lte",
            "value_number": 4500,
            "item_code": "rent_monthly",
        },
    )
    support.confirm_item(
        client,
        support.create_item(client, properties[0]["id"], value_number=4200)["id"],
    )
    support.confirm_item(
        client,
        support.create_item(client, properties[1]["id"], value_number=4800)["id"],
    )
    return plan, properties, comparison


def _count(comparison_id: str, key: str) -> int:
    with support.db_session() as db:
        return db.execute(
            text(
                "SELECT count(*) FROM comparison_results "
                "WHERE comparison_plan_id = :cid AND idempotency_key = :key"
            ),
            {"cid": comparison_id, "key": key},
        ).scalar_one()


def _snapshot(result_id: str) -> dict:
    with support.db_session() as db:
        return db.execute(
            text("SELECT snapshot FROM comparison_results WHERE id = :id"),
            {"id": result_id},
        ).scalar_one()


def test_replay_new_key_and_same_key_after_input_change(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _plan, properties, comparison = _seed(client)
        key = "m10b-idem-0001"
        first = support.generate(client, comparison["id"], key)
        assert first.status_code == 200, first.text
        assert first.json()["replayed"] is False
        first_id = first.json()["id"]
        original = _snapshot(first_id)

        replay = support.generate(client, comparison["id"], key)
        assert replay.status_code == 200, replay.text
        assert replay.json()["replayed"] is True
        assert replay.json()["id"] == first_id
        assert _count(comparison["id"], key) == 1

        support.create_item(client, properties[0]["id"], value_number=4100)
        after_change = support.generate(client, comparison["id"], key)
        assert after_change.status_code == 200, after_change.text
        assert after_change.json()["replayed"] is True
        assert after_change.json()["id"] == first_id
        assert after_change.json()["stale"] is True
        assert after_change.json()["stale_reason"] == ["item_changed"]
        assert _snapshot(first_id) == original

        second_key = "m10b-idem-0002"
        fresh = support.generate(client, comparison["id"], second_key)
        assert fresh.status_code == 200, fresh.text
        assert fresh.json()["replayed"] is False
        assert fresh.json()["id"] != first_id
        assert fresh.json()["stale"] is False
        assert _count(comparison["id"], second_key) == 1

        other = support.create_comparison(
            client, _plan["id"], property_ids=[row["id"] for row in properties]
        )
        conflict = support.generate(client, other["id"], key)
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["code"] == "STATE_ILLEGAL"


def test_concurrent_same_key_creates_one_row(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _plan, _properties, comparison = _seed(client)

    key = "m10b-idem-concurrent"

    def worker():
        with support.db_session() as db:
            dto = service.generate(db, user, uuid.UUID(comparison["id"]), key)
            db.commit()
            return dto

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: worker(), range(2)))

    assert len({result.id for result in results}) == 1
    assert sorted(result.replayed for result in results) == [False, True]
    assert _count(comparison["id"], key) == 1


def test_concurrent_different_keys_create_two_rows(tmp_path: Path):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _plan, _properties, comparison = _seed(client)

    def worker(key: str):
        with support.db_session() as db:
            dto = service.generate(db, user, uuid.UUID(comparison["id"]), key)
            db.commit()
            return dto

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, ["m10b-idem-a", "m10b-idem-b"]))

    assert {result.replayed for result in results} == {False}
    assert len({result.id for result in results}) == 2
    with support.db_session() as db:
        count = db.execute(
            text(
                "SELECT count(*) FROM comparison_results WHERE comparison_plan_id = :cid"
            ),
            {"cid": comparison["id"]},
        ).scalar_one()
    assert count == 2


def test_failed_transaction_leaves_no_key_and_allows_retry(tmp_path: Path, monkeypatch):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _plan, _properties, comparison = _seed(client)

    key = "m10b-idem-retry-01"
    original = repo.insert_result

    def broken(db, row):
        raise RuntimeError("simulated insert failure")

    monkeypatch.setattr(repo, "insert_result", broken)
    with support.db_session() as db:
        with pytest.raises(RuntimeError):
            service.generate(db, user, uuid.UUID(comparison["id"]), key)
        db.rollback()
    assert _count(comparison["id"], key) == 0

    monkeypatch.setattr(repo, "insert_result", original)
    with support.db_session() as db:
        result = service.generate(db, user, uuid.UUID(comparison["id"]), key)
        db.commit()
        assert result.replayed is False
    assert _count(comparison["id"], key) == 1


# ---------------------------------------------------------------------------
# REPEATABLE READ races. The CMP-07 route builds its own session with that
# isolation level; these helpers reproduce the same shape and order the two
# transactions deterministically: the first one holds the advisory lock and is
# paused, the second one starts (so its snapshot is fixed) and blocks on the
# lock, then the first one is released and commits.
# ---------------------------------------------------------------------------


@contextmanager
def _rr_session() -> Iterator[Session]:
    """Same session shape as the CMP-07 route: REPEATABLE READ, caller commits."""
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True).execution_options(
        isolation_level="REPEATABLE READ"
    )
    session = Session(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _one_shot_pause(original: Callable) -> tuple[Callable, Event, Event]:
    """Wrap ``original`` so the first caller blocks until the release event is set."""
    entered, release = Event(), Event()
    guard = Lock()
    armed = True

    def paused(*args, **kwargs):
        nonlocal armed
        with guard:
            pause, armed = armed, False
        if pause:
            entered.set()
            assert release.wait(10), "the paused caller was never released"
        return original(*args, **kwargs)

    return paused, entered, release


def _wait_for_advisory_waiter(timeout: float = 10.0) -> bool:
    """Return once a session is blocked on an advisory lock in this database."""
    deadline = time.monotonic() + timeout
    engine = create_engine(os.environ["DATABASE_URL"])
    try:
        while time.monotonic() < deadline:
            with engine.connect() as connection:
                waiting = connection.execute(
                    text(
                        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                        "AND NOT granted AND database = "
                        "(SELECT oid FROM pg_database WHERE datname = current_database())"
                    )
                ).scalar_one()
            if waiting:
                return True
            time.sleep(0.01)
        return False
    finally:
        engine.dispose()


def _run_in_thread(target: Callable) -> tuple[Thread, dict]:
    """Run ``target`` on a thread; collect its return value or exception."""
    outcome: dict = {}

    def runner() -> None:
        try:
            outcome["value"] = target()
        except BaseException as exc:  # surfaced through the assertions below
            outcome["error"] = exc

    thread = Thread(target=runner)
    thread.start()
    return thread, outcome


def _generate_rr(user, comparison_id: uuid.UUID, key: str):
    """service.generate under REPEATABLE READ; roll back on any error like the route."""
    with _rr_session() as db:
        try:
            dto = service.generate(db, user, comparison_id, key)
        except BaseException:
            db.rollback()
            raise
        db.commit()
        return dto


def _patch_dimensions(user, comparison_id: uuid.UUID):
    """CMP-04's service in a default READ COMMITTED session, like its route."""
    floor = ComparisonDimensionInput(
        name="楼层", item_code=None, note=None, source="custom", sort_order=1
    )
    with support.db_session() as db:
        try:
            dto = service.replace_dimensions(db, user, comparison_id, [floor])
        except BaseException:
            db.rollback()
            raise
        db.commit()
        return dto


def _join(*threads: Thread) -> None:
    for thread in threads:
        thread.join(10)
    assert not any(thread.is_alive() for thread in threads)


def test_rr_same_key_race_loser_gets_409_and_retry_replays(tmp_path: Path, monkeypatch):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _plan, _properties, comparison = _seed(client)
    comparison_id = uuid.UUID(comparison["id"])
    key = "m10b-rr-same-key"

    paused, entered, release = _one_shot_pause(snapshot_builder.build_snapshot)
    monkeypatch.setattr(snapshot_builder, "build_snapshot", paused)

    winner_thread, winner = _run_in_thread(lambda: _generate_rr(user, comparison_id, key))
    try:
        assert entered.wait(10)
        loser_thread, loser = _run_in_thread(lambda: _generate_rr(user, comparison_id, key))
        # The loser's snapshot is fixed before the winner commits.
        assert _wait_for_advisory_waiter()
    finally:
        release.set()
    _join(winner_thread, loser_thread)

    assert "error" not in winner, winner.get("error")
    assert winner["value"].replayed is False
    assert _count(comparison["id"], key) == 1
    # The loser cannot see the winner's row in its snapshot; it must fail with
    # the contract's conflict code, not an unhandled integrity error.
    assert isinstance(loser.get("error"), AppError), loser
    assert loser["error"].code == "STATE_ILLEGAL"
    assert loser["error"].http_status == 409

    replay = _generate_rr(user, comparison_id, key)
    assert replay.replayed is True
    assert replay.id == winner["value"].id


def test_rr_same_key_race_through_the_api_is_409_not_500(tmp_path: Path, monkeypatch):
    user = support.new_user()
    support.provision_user(user)
    # Two apps on two TestClient event loops stand in for two worker processes.
    # The route itself opens the REPEATABLE READ session.
    applications = [support.build_app(tmp_path, user), support.build_app(tmp_path, user)]
    for application in applications:
        application.add_middleware(RequestContextMiddleware)
    try:
        with TestClient(
            applications[0], raise_server_exceptions=False
        ) as first, TestClient(
            applications[1], raise_server_exceptions=False
        ) as second:
            _plan, _properties, comparison = _seed(first)
            key = "m10b-rr-api-same-key"

            paused, entered, release = _one_shot_pause(snapshot_builder.build_snapshot)
            monkeypatch.setattr(snapshot_builder, "build_snapshot", paused)

            winner_thread, winner = _run_in_thread(
                lambda: support.generate(first, comparison["id"], key)
            )
            try:
                assert entered.wait(10)
                loser_thread, loser = _run_in_thread(
                    lambda: support.generate(second, comparison["id"], key)
                )
                assert _wait_for_advisory_waiter()
            finally:
                release.set()
            _join(winner_thread, loser_thread)

            assert "error" not in winner, winner.get("error")
            assert winner["value"].status_code == 200, winner["value"].text
            assert winner["value"].json()["replayed"] is False
            assert "error" not in loser, loser.get("error")
            assert loser["value"].status_code == 409, loser["value"].text
            assert loser["value"].json()["code"] == "STATE_ILLEGAL"
            assert _count(comparison["id"], key) == 1

            replay = support.generate(first, comparison["id"], key)
            assert replay.status_code == 200, replay.text
            assert replay.json()["replayed"] is True
            assert replay.json()["id"] == winner["value"].json()["id"]
    finally:
        for application in applications:
            application.state.engine.dispose()


def test_rr_cmp04_committing_during_generate_wait_is_409_then_retry(tmp_path: Path, monkeypatch):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _plan, _properties, comparison = _seed(client)
    comparison_id = uuid.UUID(comparison["id"])
    key = "m10b-rr-cmp04-first"

    # Pause CMP-04 after its writes, before commit.
    original_dto = service._plan_dto
    entered, release = Event(), Event()

    def paused_dto(db, row):
        db.flush()
        entered.set()
        assert release.wait(10)
        return original_dto(db, row)

    monkeypatch.setattr(service, "_plan_dto", paused_dto)
    patch_thread, patch = _run_in_thread(lambda: _patch_dimensions(user, comparison_id))
    try:
        assert entered.wait(10)
        generate_thread, generate = _run_in_thread(
            lambda: _generate_rr(user, comparison_id, key)
        )
        assert _wait_for_advisory_waiter()
    finally:
        release.set()
    _join(patch_thread, generate_thread)
    monkeypatch.setattr(service, "_plan_dto", original_dto)

    assert "error" not in patch, patch.get("error")
    assert [dimension.name for dimension in patch["value"].dimensions] == ["楼层"]
    assert _count(comparison["id"], key) == 0
    # REPEATABLE READ cannot lock a row that was updated after its snapshot;
    # the route must report the contract's conflict code.
    assert isinstance(generate.get("error"), AppError), generate
    assert generate["error"].code == "STATE_ILLEGAL"
    assert generate["error"].http_status == 409

    retried = _generate_rr(user, comparison_id, key)
    assert retried.replayed is False
    assert retried.stale is False
    assert [row.dimension.name for row in retried.rows] == ["楼层"]


def test_rr_generate_first_then_cmp04_waits_and_old_result_is_stale(tmp_path: Path, monkeypatch):
    user = support.new_user()
    support.provision_user(user)
    with support.api_client(tmp_path, user) as client:
        _plan, _properties, comparison = _seed(client)
    comparison_id = uuid.UUID(comparison["id"])
    key = "m10b-rr-generate-first"

    paused, entered, release = _one_shot_pause(snapshot_builder.build_snapshot)
    monkeypatch.setattr(snapshot_builder, "build_snapshot", paused)
    generate_thread, generate = _run_in_thread(
        lambda: _generate_rr(user, comparison_id, key)
    )
    try:
        assert entered.wait(10)
        patch_thread, patch = _run_in_thread(lambda: _patch_dimensions(user, comparison_id))
        assert _wait_for_advisory_waiter()
    finally:
        release.set()
    _join(generate_thread, patch_thread)

    assert "error" not in generate, generate.get("error")
    assert "error" not in patch, patch.get("error")
    result = generate["value"]
    assert result.replayed is False
    # The snapshot was fixed before CMP-04 committed.
    assert [row.dimension.name for row in result.rows] == ["租金", "押金"]
    assert [dimension.name for dimension in patch["value"].dimensions] == ["楼层"]

    with support.db_session() as db:
        detail = service.get_result(db, user, result.id)
        plan = service.get_plan(db, user, comparison_id)
    assert detail.stale is True
    assert detail.stale_reason == ["dimension_changed"]
    assert [dimension.name for dimension in plan.dimensions] == ["楼层"]
