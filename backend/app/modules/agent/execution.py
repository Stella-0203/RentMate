"""Run one claimed agent job outside a model-call transaction.

The handler returns a structured result. A success callback and ``complete``
share one transaction. Renewal uses its own short transaction. This module
does not write information items, assertions, or extracted claims.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.modules.agent.evidence import filter_evidence
from app.modules.agent.jobs import (
    ClaimedJob,
    cancel,
    complete,
    fail,
    lease_is_current,
    lock_owned_job,
    renew_lease,
    renewal_due,
)
from app.modules.agent.llm import ValidatedOutput

logger = logging.getLogger("rentmate.agent.execution")
_HANDLER_ERROR = "handler_error"


class ResultCallback(Protocol):
    """Persist one already filtered result. The caller owns the transaction."""

    def __call__(self, db: Session, job: ClaimedJob, output: ValidatedOutput) -> None: ...


class TerminalFailureCallback(Protocol):
    """Run in the same transaction as a terminal ``failed`` update. Do not commit."""

    def __call__(self, db: Session, job: ClaimedJob) -> None: ...


class Renew(Protocol):
    """Extend the lease in a short transaction. False means the lease is lost."""

    def __call__(self, now: datetime) -> bool: ...


class AgentHandler(Protocol):
    """Produce a result without holding a database write transaction."""

    def __call__(
        self,
        job: ClaimedJob,
        payload: Mapping[str, Any],
        source_text: str,
        renew: Renew,
    ) -> "HandlerResult": ...


@dataclass(frozen=True)
class HandlerResult:
    """What the handler asks the worker to do after the model call returns.

    ``evidence_text`` is the source for the excerpt check when the handler
    loaded that source itself. ``None`` keeps the ``source_text`` argument.
    """

    action: Literal["success", "failure", "cancel"]
    output: ValidatedOutput | None = None
    error_code: str = _HANDLER_ERROR
    last_error: str = ""
    evidence_text: str | None = None


@dataclass(frozen=True)
class ExecutionStatus:
    """How the worker finished this claim. ``rejected`` means the fence refused."""

    outcome: Literal["succeeded", "failed", "cancelled", "rejected"]
    dropped: int = 0


class LeaseKeeper:
    """Renew on demand. A failed renewal blocks the later callback."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        job: ClaimedJob,
    ) -> None:
        self._factory = factory
        self._job = job
        self._last_renewed_at: datetime | None = None
        self.lost = False

    def renew(self, now: datetime) -> bool:
        if self.lost:
            return False
        session = self._factory()
        try:
            if renewal_due(self._job.started_at, now, self._last_renewed_at):
                accepted = renew_lease(session, self._job.id, self._job.worker_id, now)
                if not accepted:
                    session.rollback()
                    self.lost = True
                    return False
                session.commit()
                self._last_renewed_at = now
                return True
            current = lease_is_current(session, self._job.id, self._job.worker_id, now)
            session.rollback()
            if not current:
                self.lost = True
            return current
        except Exception:
            session.rollback()
            self.lost = True
            logger.error("worker renew failed job_id=%s", self._job.id)
            return False
        finally:
            session.close()


def execute_claimed(
    factory: sessionmaker[Session],
    claimed: ClaimedJob,
    payload: Mapping[str, Any],
    handler: AgentHandler,
    callback: ResultCallback,
    *,
    source_text: str,
    clock: Callable[[], datetime],
    on_terminal_failure: TerminalFailureCallback | None = None,
) -> ExecutionStatus:
    """Run the handler, then cancel, fail, or commit the callback with complete.

    ``clock`` is read after the handler returns. It is the time used for the
    fence. Model work and the handler itself run with no write transaction open.
    """

    keeper = LeaseKeeper(factory, claimed)
    try:
        result = handler(claimed, payload, source_text, keeper.renew)
    except Exception as exc:
        logger.error("worker handler failed: %s", type(exc).__name__)
        accepted = _fail_job(
            factory,
            claimed,
            _HANDLER_ERROR,
            type(exc).__name__,
            clock(),
            on_terminal_failure,
        )
        return ExecutionStatus("failed" if accepted else "rejected")
    at = clock()
    if keeper.lost:
        logger.error("worker renewal rejected job_id=%s", claimed.id)
        return ExecutionStatus("rejected")
    if result.action == "cancel":
        accepted = _cancel_job(factory, claimed, result.last_error or "target invalid", at)
        return ExecutionStatus("cancelled" if accepted else "rejected")
    if result.action == "failure" or result.output is None:
        accepted = _fail_job(
            factory,
            claimed,
            result.error_code or _HANDLER_ERROR,
            result.last_error or result.action,
            at,
            on_terminal_failure,
        )
        return ExecutionStatus("failed" if accepted else "rejected")
    source = source_text if result.evidence_text is None else result.evidence_text
    checked = filter_evidence(result.output, source)
    outcome = _commit_callback(
        factory,
        claimed,
        callback,
        checked.output,
        at,
        on_terminal_failure,
    )
    return ExecutionStatus(outcome, checked.dropped)


def _commit_callback(
    factory: sessionmaker[Session],
    claimed: ClaimedJob,
    callback: ResultCallback,
    output: ValidatedOutput,
    now: datetime,
    on_terminal_failure: TerminalFailureCallback | None,
) -> Literal["succeeded", "failed", "rejected"]:
    """Lock, call back, and complete in one transaction.

    A fence rejection rolls back and does not call fail. A callback exception
    rolls back, then records the failure in a separate transaction.
    """

    session = factory()
    try:
        if not lock_owned_job(session, claimed.id, claimed.worker_id, now):
            session.rollback()
            logger.error("worker callback fence rejected job_id=%s", claimed.id)
            return "rejected"
        callback(session, claimed, output)
        if not complete(session, claimed.id, claimed.worker_id, now):
            session.rollback()
            logger.error("worker complete rejected job_id=%s", claimed.id)
            return "rejected"
        session.commit()
        return "succeeded"
    except Exception as exc:
        session.rollback()
        logger.error("worker callback failed: %s", type(exc).__name__)
        accepted = _fail_job(
            factory,
            claimed,
            _HANDLER_ERROR,
            type(exc).__name__,
            now,
            on_terminal_failure,
        )
        return "failed" if accepted else "rejected"
    finally:
        session.close()


def _fail_job(
    factory: sessionmaker[Session],
    claimed: ClaimedJob,
    error_code: str,
    last_error: str,
    now: datetime,
    on_terminal_failure: TerminalFailureCallback | None = None,
) -> bool:
    """Fail the job. A terminal ``failed`` row runs the callback before commit.

    A requeue does not run the callback. The callback sees the failed row and
    must not commit. An exception rolls back the status change as well.
    """

    session = factory()
    try:
        accepted = fail(session, claimed.id, claimed.worker_id, error_code, last_error, now)
        if not accepted:
            session.rollback()
            logger.error("worker fail rejected job_id=%s", claimed.id)
            return False
        if on_terminal_failure is not None and _job_status(session, claimed.id) == "failed":
            on_terminal_failure(session, claimed)
        session.commit()
        return True
    except Exception as exc:
        session.rollback()
        logger.error("worker fail failed: %s", type(exc).__name__)
        return False
    finally:
        session.close()


def _job_status(session: Session, job_id: object) -> str | None:
    return session.execute(
        text("SELECT status FROM agent_jobs WHERE id = :id"),
        {"id": job_id},
    ).scalar_one_or_none()


def _cancel_job(
    factory: sessionmaker[Session],
    claimed: ClaimedJob,
    reason: str,
    now: datetime,
) -> bool:
    session = factory()
    try:
        accepted = cancel(session, claimed.id, claimed.worker_id, now, reason)
        if accepted:
            session.commit()
        else:
            session.rollback()
            logger.error("worker cancel rejected job_id=%s", claimed.id)
        return accepted
    except Exception as exc:
        session.rollback()
        logger.error("worker cancel failed: %s", type(exc).__name__)
        return False
    finally:
        session.close()
