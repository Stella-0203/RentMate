"""Run one claimed agent job outside a model-call transaction.

The handler returns a structured result. A success callback and ``complete``
share one transaction. Renewal uses its own short transaction. This module
does not write information items, assertions, or extracted claims.
"""

import json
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
from app.modules.agent.llm import FAILURE_SCHEMA, ValidatedOutput
from app.modules.agent.request_authorization import (
    reset_authorized_request_snapshot,
    set_authorized_request_snapshot,
)

logger = logging.getLogger("rentmate.agent.execution")
_HANDLER_ERROR = "handler_error"


class ResultCallback(Protocol):
    """Persist one already filtered result. The caller owns the transaction.

    A returned object may expose a ``created`` count or be an int; the
    execution audit records that number without changing persistence semantics.
    """

    def __call__(self, db: Session, job: ClaimedJob, output: ValidatedOutput) -> object | None: ...


class TerminalFailureCallback(Protocol):
    """Run in the same transaction as a terminal ``failed`` update. Do not commit."""

    def __call__(self, db: Session, job: ClaimedJob) -> None: ...


class Renew(Protocol):
    """Extend the lease using the execution clock. False means the lease is lost."""

    def __call__(self) -> bool: ...


class AgentHandler(Protocol):
    """Produce a result without holding a database write transaction."""

    def __call__(
        self,
        job: ClaimedJob,
        payload: Mapping[str, Any],
        source_text: str,
        renew: Renew,
    ) -> "HandlerResult": ...


class PreflightCheck(Protocol):
    """Re-validate authorization/config/content immediately before handler."""

    def __call__(self, job: ClaimedJob) -> "HandlerResult | None": ...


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
    retryable: bool = True
    model: str | None = None
    prompt_version: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_ms: int | None = None
    finish_reason: str | None = None
    truncated: bool = False
    empty_content: bool = False
    raw_candidate_count: int | None = None
    schema_candidate_count: int | None = None
    locators_verified: bool = False
    # Layered, content-free diagnostics carried from AgentResult to the audit.
    schema_error: str | None = None
    schema_error_count: int | None = None
    primary_failure: str | None = None
    repair_blocked_by: str | None = None
    repair_blocked_by_budget: bool = False
    repair_attempted: bool = False
    json_parse_status: str | None = None
    schema_validation_status: str | None = None


@dataclass(frozen=True)
class ExecutionStatus:
    """How the worker finished this claim. ``rejected`` means the fence refused."""

    outcome: Literal["succeeded", "failed", "cancelled", "rejected"]
    dropped: int = 0
    persisted_count: int | None = None


class LeaseKeeper:
    """Renew on demand. A failed renewal blocks the later callback."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        job: ClaimedJob,
        clock: Callable[[], datetime],
    ) -> None:
        self._factory = factory
        self._job = job
        self._clock = clock
        self._last_renewed_at: datetime | None = None
        self.lost = False

    def renew_now(self) -> bool:
        """Renew at the executor's clock, keeping fake-time tests deterministic."""

        return self.renew(self._clock())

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
    preflight: PreflightCheck | None = None,
) -> ExecutionStatus:
    """Run the handler, then cancel, fail, or commit the callback with complete.

    ``clock`` is read after the handler returns. It is the time used for the
    fence. Model work and the handler itself run with no write transaction open.
    ``preflight`` runs before the handler/model call and can cancel or fail the
    Job without consuming a model call.
    """

    keeper = LeaseKeeper(factory, claimed, clock)
    if preflight is not None:
        try:
            blocked = preflight(claimed)
        except Exception as exc:
            logger.error("worker preflight failed: %s", type(exc).__name__)
            accepted = _fail_job(
                factory,
                claimed,
                _HANDLER_ERROR,
                "preflight_error",
                clock(),
                on_terminal_failure,
                retryable=False,
            )
            outcome = "failed" if accepted else "rejected"
            _log_audit(claimed, None, outcome, "authorization")
            return ExecutionStatus(outcome)
        if blocked is not None:
            at_preflight = clock()
            if blocked.action == "cancel":
                accepted = _cancel_job(
                    factory, claimed, blocked.last_error or "target invalid", at_preflight
                )
                outcome = "cancelled" if accepted else "rejected"
                _log_audit(claimed, blocked, outcome, "cancelled")
                return ExecutionStatus(outcome)
            if blocked.action == "failure" or blocked.output is None:
                accepted = _fail_job(
                    factory,
                    claimed,
                    blocked.error_code or _HANDLER_ERROR,
                    blocked.last_error or "authorization_invalid",
                    at_preflight,
                    on_terminal_failure,
                    retryable=blocked.retryable,
                    audit=blocked,
                )
                outcome = "failed" if accepted else "rejected"
                _log_audit(
                    claimed,
                    blocked,
                    outcome,
                    _failure_stage(blocked),
                )
                return ExecutionStatus(outcome)
    take_snapshot = getattr(preflight, "take_snapshot", None)
    snapshot = take_snapshot(claimed.id) if callable(take_snapshot) else None
    snapshot_token = set_authorized_request_snapshot(snapshot)
    try:
        result = handler(claimed, payload, source_text, keeper.renew_now)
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
        outcome = "failed" if accepted else "rejected"
        _log_audit(claimed, None, outcome, "handler")
        return ExecutionStatus(outcome)
    finally:
        reset_authorized_request_snapshot(snapshot_token)
    at = clock()
    if keeper.lost:
        logger.error("worker renewal rejected job_id=%s", claimed.id)
        _log_audit(claimed, result, "rejected", "fence")
        return ExecutionStatus("rejected")
    if result.action == "cancel":
        accepted = _cancel_job(factory, claimed, result.last_error or "target invalid", at)
        outcome = "cancelled" if accepted else "rejected"
        _log_audit(claimed, result, outcome, "cancelled")
        return ExecutionStatus(outcome)
    if result.action == "failure" or result.output is None:
        accepted = _fail_job(
            factory,
            claimed,
            result.error_code or _HANDLER_ERROR,
            result.last_error or result.action,
            at,
            on_terminal_failure,
            retryable=result.retryable,
            audit=result,
        )
        outcome = "failed" if accepted else "rejected"
        _log_audit(claimed, result, outcome, _failure_stage(result))
        return ExecutionStatus(outcome)
    source = source_text if result.evidence_text is None else result.evidence_text
    checked = filter_evidence(
        result.output,
        source,
        preserve_locators=result.locators_verified,
    )
    outcome, persisted_count = _commit_callback(
        factory,
        claimed,
        callback,
        checked.output,
        at,
        on_terminal_failure,
        audit=result,
    )
    stage = (
        "completed"
        if outcome == "succeeded"
        else "persist"
        if outcome == "failed"
        else "fence"
    )
    _log_audit(
        claimed,
        result,
        outcome,
        stage,
        checked=checked,
        persisted_count=persisted_count,
    )
    return ExecutionStatus(outcome, checked.dropped, persisted_count)


def _commit_callback(
    factory: sessionmaker[Session],
    claimed: ClaimedJob,
    callback: ResultCallback,
    output: ValidatedOutput,
    now: datetime,
    on_terminal_failure: TerminalFailureCallback | None,
    *,
    audit: HandlerResult | None = None,
) -> tuple[Literal["succeeded", "failed", "rejected"], int | None]:
    """Lock, call back, and complete in one transaction.

    A fence rejection rolls back and does not call fail. A callback exception
    rolls back, then records the failure in a separate transaction.
    """

    session = factory()
    try:
        if not lock_owned_job(session, claimed.id, claimed.worker_id, now):
            session.rollback()
            logger.error("worker callback fence rejected job_id=%s", claimed.id)
            return "rejected", None
        persisted = callback(session, claimed, output)
        _record_audit(session, claimed.id, audit)
        if not complete(session, claimed.id, claimed.worker_id, now):
            session.rollback()
            logger.error("worker complete rejected job_id=%s", claimed.id)
            return "rejected", None
        session.commit()
        return "succeeded", _persisted_count(persisted)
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
            audit=audit,
        )
        return ("failed" if accepted else "rejected"), None
    finally:
        session.close()


def _persisted_count(value: object | None) -> int | None:
    """Read a persistence result without assuming one callback return type."""

    if isinstance(value, int) and not isinstance(value, bool):
        return value
    created = getattr(value, "created", None)
    return created if isinstance(created, int) and not isinstance(created, bool) else None


def _failure_stage(result: HandlerResult) -> str:
    if result.truncated or result.finish_reason == "length":
        return "output_truncated"
    if result.primary_failure == FAILURE_SCHEMA or result.error_code == FAILURE_SCHEMA:
        return "schema"
    if result.error_code in {
        "model_call_budget_exhausted",
        "model_call_budget_unavailable",
    }:
        return "budget"
    if result.error_code in {
        "authorization_mismatch",
        "authorization_invalid",
    }:
        return "authorization"
    return "model"


def failure_detail(result: object, code: str) -> str:
    """Keep the public failure code stable while recording the provider-output reason.

    A boundary refusal (for example the per-Job call budget blocking a repair
    call) must not hide the first invalid response. The returned detail is a
    short, content-free ASCII string built from controlled field paths and
    error types only.
    """

    if getattr(result, "truncated", False):
        return "output_truncated"
    if getattr(result, "empty_content", False):
        return "empty_content"
    blocked = getattr(result, "repair_blocked_by", None)
    primary = getattr(result, "primary_failure", None)
    schema_error = getattr(result, "schema_error", None)
    if blocked and primary == FAILURE_SCHEMA:
        reason = schema_error or "invalid"
        return f"schema_invalid:{reason};repair_blocked_by={blocked}"[:400]
    if code == FAILURE_SCHEMA and schema_error:
        return f"schema_invalid:{schema_error}"[:400]
    return code


def _output_count(output: ValidatedOutput) -> int | None:
    for name in ("candidates", "claims", "items"):
        value = getattr(output, name, None)
        if isinstance(value, (list, tuple)):
            return len(value)
    return None


def _log_audit(
    job: ClaimedJob,
    result: HandlerResult | None,
    outcome: str,
    stage: str,
    *,
    checked: object | None = None,
    persisted_count: int | None = None,
) -> None:
    """Emit one structured line with counts only; never material text or secrets."""

    evidence_input = None
    evidence_kept = None
    evidence_dropped = None
    drop_reasons: Mapping[str, int] = {}
    if checked is not None:
        evidence_kept = _output_count(getattr(checked, "output"))
        evidence_dropped = getattr(checked, "dropped", None)
        drop_reasons = getattr(checked, "drop_reasons", {}) or {}
        if result is not None and result.schema_candidate_count is not None:
            evidence_input = result.schema_candidate_count
        elif evidence_kept is not None and evidence_dropped is not None:
            evidence_input = evidence_kept + evidence_dropped
    schema_count = result.schema_candidate_count if result is not None else None
    payload = {
        "event": "agent_audit",
        "job_id": str(job.id),
        "task_type": job.task_type,
        "outcome": outcome,
        "stage": stage,
        "model": result.model if result is not None else None,
        "prompt_version": result.prompt_version if result is not None else None,
        "finish_reason": result.finish_reason if result is not None else None,
        "truncated": result.truncated if result is not None else None,
        "empty_content": result.empty_content if result is not None else None,
        "tokens_in": result.tokens_in if result is not None else None,
        "tokens_out": result.tokens_out if result is not None else None,
        "latency_ms": result.latency_ms if result is not None else None,
        "raw_candidate_count": result.raw_candidate_count if result is not None else None,
        "schema_candidate_count": schema_count,
        "schema_error_count": result.schema_error_count if result is not None else None,
        "schema_error": result.schema_error if result is not None else None,
        "json_parse_status": result.json_parse_status if result is not None else None,
        "schema_validation_status": (
            result.schema_validation_status if result is not None else None
        ),
        "primary_failure": result.primary_failure if result is not None else None,
        "repair_attempted": result.repair_attempted if result is not None else None,
        "repair_blocked_by": result.repair_blocked_by if result is not None else None,
        "repair_blocked_by_budget": (
            result.repair_blocked_by_budget if result is not None else None
        ),
        "empty_output": (schema_count == 0) if schema_count is not None else None,
        "evidence_input_count": evidence_input,
        "evidence_kept_count": evidence_kept,
        "evidence_dropped": evidence_dropped,
        "evidence_drop_reasons": dict(drop_reasons),
        "persisted_count": persisted_count,
        "error_code": (
            "persistence_error"
            if stage == "persist"
            else result.error_code
            if result is not None
            and stage in {"model", "schema", "budget", "output_truncated", "handler"}
            else None
        ),
    }
    logger.info("agent_audit %s", json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _fail_job(
    factory: sessionmaker[Session],
    claimed: ClaimedJob,
    error_code: str,
    last_error: str,
    now: datetime,
    on_terminal_failure: TerminalFailureCallback | None = None,
    *,
    retryable: bool = True,
    audit: HandlerResult | None = None,
) -> bool:
    """Fail the job. A terminal ``failed`` row runs the callback before commit.

    A requeue does not run the callback. The callback sees the failed row and
    must not commit. An exception rolls back the status change as well.
    """

    session = factory()
    try:
        accepted = fail(
            session,
            claimed.id,
            claimed.worker_id,
            error_code,
            last_error,
            now,
            retryable=retryable,
        )
        if not accepted:
            session.rollback()
            logger.error("worker fail rejected job_id=%s", claimed.id)
            return False
        _record_audit(session, claimed.id, audit)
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


def _record_audit(
    session: Session,
    job_id: object,
    audit: HandlerResult | None,
) -> None:
    """Write model/prompt/token/latency fields on the same transaction, when known."""

    if audit is None:
        return
    if all(
        value is None
        for value in (
            audit.model,
            audit.prompt_version,
            audit.tokens_in,
            audit.tokens_out,
            audit.latency_ms,
        )
    ):
        return
    session.execute(
        text(
            """
            UPDATE agent_jobs
            SET model = COALESCE(:model, model),
                prompt_version = COALESCE(:prompt_version, prompt_version),
                tokens_in = COALESCE(:tokens_in, tokens_in),
                tokens_out = COALESCE(:tokens_out, tokens_out),
                latency_ms = COALESCE(:latency_ms, latency_ms)
            WHERE id = :id
            """
        ),
        {
            "id": job_id,
            "model": audit.model,
            "prompt_version": audit.prompt_version,
            "tokens_in": audit.tokens_in,
            "tokens_out": audit.tokens_out,
            "latency_ms": audit.latency_ms,
        },
    )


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
