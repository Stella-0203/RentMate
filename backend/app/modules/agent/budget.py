"""Hard per-Job provider-call budget.

The counter lives in the existing ``agent_jobs.payload`` JSONB under a
reserved key. It is not exposed by the Job API and does not change the Job
state machine or schema. Each reservation is committed before the provider
request, so a crash, a schema repair, or a later Worker attempt can never
silently reset the count.

The Worker passes ``PostgresJobCallBudget`` through ``AgentGateway``. The
gateway reserves before every model call, including the one repair call.
"""

from __future__ import annotations

import json
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.modules.agent.jobs import ClaimedJob
from app.modules.agent.llm import FAILURE_BUDGET, FAILURE_BUDGET_UNAVAILABLE

MODEL_CALLS_KEY = "_model_calls"


class CallBudget(Protocol):
    """A synchronous pre-call reservation."""

    def reserve(self) -> None: ...


class ModelCallBudgetError(RuntimeError):
    """Base class for a refused reservation. No provider call may follow."""

    code: str

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ModelCallBudgetExceeded(ModelCallBudgetError):
    """The Job used its full budget."""

    def __init__(self, used: int, maximum: int) -> None:
        super().__init__(FAILURE_BUDGET)
        self.used = used
        self.maximum = maximum


class ModelCallBudgetUnavailable(ModelCallBudgetError):
    """The counter or Job ownership could not be verified; fail closed."""

    def __init__(self, detail: str) -> None:
        super().__init__(FAILURE_BUDGET_UNAVAILABLE)
        self.detail = detail


class ModelCallBudget:
    """In-process budget for direct gateway use and tests.

    A production Worker uses :class:`PostgresJobCallBudget`; this class keeps
    the same refusal semantics without opening a database session.
    """

    def __init__(self, max_calls: int) -> None:
        if isinstance(max_calls, bool) or not isinstance(max_calls, int) or max_calls < 1:
            raise ValueError("max_calls must be a positive integer")
        self.max_calls = max_calls
        self.used = 0

    def reserve(self) -> None:
        if self.used >= self.max_calls:
            raise ModelCallBudgetExceeded(self.used, self.max_calls)
        self.used += 1


class PostgresJobCallBudget:
    """Persist one Job's call counter in ``agent_jobs.payload``.

    The SELECT takes a row lock and checks the same worker/lease fence as the
    execution path. A reservation only succeeds while this Worker owns the
    Job, and the new count is committed before the model call starts.
    """

    def __init__(
        self,
        factory: sessionmaker[Session],
        job: ClaimedJob,
        max_calls: int,
    ) -> None:
        if isinstance(max_calls, bool) or not isinstance(max_calls, int) or max_calls < 1:
            raise ValueError("max_calls must be a positive integer")
        self._factory = factory
        self._job_id = job.id
        self._worker_id = job.worker_id
        self._max_calls = max_calls

    def reserve(self) -> None:
        session = self._factory()
        try:
            row = session.execute(
                text(
                    """
                    SELECT payload
                    FROM agent_jobs
                    WHERE id = :id
                      AND worker_id = :worker_id
                      AND status = 'running'
                      AND lease_expires_at > now()
                    FOR UPDATE
                    """
                ),
                {"id": self._job_id, "worker_id": self._worker_id},
            ).first()
            if row is None:
                raise ModelCallBudgetUnavailable("job_not_owned")

            payload = row[0]
            if not isinstance(payload, dict):
                raise ModelCallBudgetUnavailable("payload_not_object")

            used = payload.get(MODEL_CALLS_KEY, 0)
            if isinstance(used, bool) or not isinstance(used, int) or used < 0:
                raise ModelCallBudgetUnavailable("invalid_counter")
            if used >= self._max_calls:
                raise ModelCallBudgetExceeded(used, self._max_calls)

            updated = dict(payload)
            updated[MODEL_CALLS_KEY] = used + 1
            result = session.execute(
                text(
                    """
                    UPDATE agent_jobs
                    SET payload = CAST(:payload AS jsonb)
                    WHERE id = :id AND worker_id = :worker_id
                    """
                ),
                {
                    "id": self._job_id,
                    "worker_id": self._worker_id,
                    "payload": json.dumps(
                        updated,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                },
            )
            if result.rowcount != 1:
                raise ModelCallBudgetUnavailable("job_not_owned")
            session.commit()
        except ModelCallBudgetError:
            session.rollback()
            raise
        except Exception as exc:  # noqa: BLE001 - always fail closed, never call
            session.rollback()
            raise ModelCallBudgetUnavailable(type(exc).__name__) from exc
        finally:
            session.close()
