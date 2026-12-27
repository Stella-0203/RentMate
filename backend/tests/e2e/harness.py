"""Budgeted wrapper for the real DeepSeek E2E path.

The production ``DeepSeekCompletion`` adapter is intentionally left unchanged.
This harness wraps its SDK client, so every real HTTP request made by the
adapter passes through the same counters and pre-flight checks.

The provider/model are fixed by this module. Configuration comes only from
``RENTMATE_E2E_*`` variables; the normal ``LLM_*``/``DATABASE_URL`` values are
never used as fallbacks.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.core.settings import Settings
from app.modules.agent.deepseek import DeepSeekCompletion
from tests.e2e.budget import BudgetLedger

FIXED_PROVIDER = "deepseek"
FIXED_MODEL = "deepseek-flash"
FIXED_BASE_URL = "https://api.deepseek.com"
E2E_ALEMBIC_REVISION = "0018_ai_task_authorization"

MAX_REQUESTS = 3
MAX_INPUT_TOKENS = 8_000
MAX_OUTPUT_TOKENS = 4_096
MAX_CALLS_PER_JOB = 1

DEV_KEY_REUSE_FLAG = "RENTMATE_E2E_ALLOW_DEV_KEY_REUSE"
KEY_SOURCE_E2E = "e2e"
KEY_SOURCE_DEV_REUSE = "dev_reuse"
KEY_SOURCES = frozenset({KEY_SOURCE_E2E, KEY_SOURCE_DEV_REUSE})
E2E_TASK_TYPE = "extract_material"

_DEV_DATABASE_NAMES = frozenset({"rentmate", "rentmate_test"})


class E2EConfigError(RuntimeError):
    """The isolated E2E environment is incomplete or unsafe."""


class BudgetExceeded(Exception):
    """A request was rejected by the budget harness.

    Pre-flight rejections happen before the wrapped client is called. Provider
    output that exceeds the requested cap is detected after the response (the
    provider has already been billed for it). ``status_code`` is deliberately
    400 so ``DeepSeekCompletion`` classifies this as a permanent configuration
    failure, never as a retryable transport failure.
    """

    status_code = 400

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class E2EConfig:
    """Explicit, isolated E2E settings. There are no defaults from Settings."""

    database_url: str
    admin_database_url: str
    database_name: str
    api_key: str = field(repr=False)
    provider: str = FIXED_PROVIDER
    model: str = FIXED_MODEL
    max_requests: int = MAX_REQUESTS
    max_input_tokens: int = MAX_INPUT_TOKENS
    max_output_tokens: int = MAX_OUTPUT_TOKENS
    key_source: str = KEY_SOURCE_E2E

    def __post_init__(self) -> None:
        if self.provider != FIXED_PROVIDER:
            raise E2EConfigError(f"provider must be {FIXED_PROVIDER}")
        if self.model != FIXED_MODEL:
            raise E2EConfigError(f"model must be {FIXED_MODEL}")
        if not self.api_key.strip():
            raise E2EConfigError("RENTMATE_E2E_API_KEY must not be empty")
        if self.key_source not in KEY_SOURCES:
            raise E2EConfigError(f"key_source must be one of {sorted(KEY_SOURCES)}")
        if self.database_name in _DEV_DATABASE_NAMES or "e2e" not in self.database_name:
            raise E2EConfigError(
                "E2E database must be an independent database whose name contains 'e2e'"
            )
        for value, name, upper in (
            (self.max_requests, "max_requests", MAX_REQUESTS),
            (self.max_input_tokens, "max_input_tokens", MAX_INPUT_TOKENS),
            (self.max_output_tokens, "max_output_tokens", MAX_OUTPUT_TOKENS),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= upper:
                raise E2EConfigError(f"{name} must be an integer in [1, {upper}]")
        for url, label in (
            (self.database_url, "RENTMATE_E2E_DATABASE_URL"),
            (self.admin_database_url, "RENTMATE_E2E_ADMIN_DATABASE_URL"),
        ):
            try:
                parsed = make_url(url)
            except Exception as exc:
                raise E2EConfigError(f"{label} is not a valid SQLAlchemy URL") from exc
            if parsed.database != self.database_name:
                raise E2EConfigError(
                    f"{label} must point at database {self.database_name!r}"
                )


def _required(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise E2EConfigError(f"{name} is required for the isolated E2E run")
    return value


def _int_env(env: Mapping[str, str], name: str, default: int, upper: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise E2EConfigError(f"{name} must be an integer") from exc
    if not 1 <= value <= upper:
        raise E2EConfigError(f"{name} must be in [1, {upper}]")
    return value


def _build_config(
    source: Mapping[str, str],
    *,
    api_key_getter: Callable[[], str],
    key_source: str,
) -> E2EConfig:
    """Build the isolated config from explicit ``RENTMATE_E2E_*`` values only."""

    # Validate the explicit isolation switches before the caller-supplied key,
    # so an empty environment always reports the first missing RENTMATE_E2E_*
    # variable rather than a key that may come from the local ``.env``.
    provider = _required(source, "RENTMATE_E2E_PROVIDER")
    model = _required(source, "RENTMATE_E2E_MODEL")
    database_name = _required(source, "RENTMATE_E2E_DATABASE_NAME")
    database_url = _required(source, "RENTMATE_E2E_DATABASE_URL")
    admin_database_url = _required(source, "RENTMATE_E2E_ADMIN_DATABASE_URL")
    return E2EConfig(
        database_url=database_url,
        admin_database_url=admin_database_url,
        database_name=database_name,
        api_key=api_key_getter(),
        provider=provider,
        model=model,
        max_requests=_int_env(
            source, "RENTMATE_E2E_MAX_REQUESTS", MAX_REQUESTS, MAX_REQUESTS
        ),
        max_input_tokens=_int_env(
            source, "RENTMATE_E2E_MAX_INPUT_TOKENS", MAX_INPUT_TOKENS, MAX_INPUT_TOKENS
        ),
        max_output_tokens=_int_env(
            source, "RENTMATE_E2E_MAX_OUTPUT_TOKENS", MAX_OUTPUT_TOKENS, MAX_OUTPUT_TOKENS
        ),
        key_source=key_source,
    )


def load_e2e_config(env: Mapping[str, str] | None = None) -> E2EConfig:
    """Read only the isolated ``RENTMATE_E2E_*`` variables.

    Deliberately no access to ``Settings``, ``.env``, ``LLM_*`` or
    ``DATABASE_URL``. Callers cannot silently reuse the development key or
    development database. Reusing the local development key requires the
    separate, explicit :func:`load_e2e_config_reusing_dev_key` entry point.
    """

    source = os.environ if env is None else env
    return _build_config(
        source,
        api_key_getter=lambda: _required(source, "RENTMATE_E2E_API_KEY"),
        key_source=KEY_SOURCE_E2E,
    )


def load_e2e_config_reusing_dev_key(
    env: Mapping[str, str] | None = None,
    *,
    dev_settings: Settings | None = None,
) -> E2EConfig:
    """Reuse the local development key only after an explicit owner opt-in.

    This is not a fallback: the caller must set
    ``RENTMATE_E2E_ALLOW_DEV_KEY_REUSE=1``. The key is read from the local
    development ``Settings`` (``.env``) and is never returned in a printable
    form: ``E2EConfig`` excludes it from ``repr``. All other isolation values
    still come from ``RENTMATE_E2E_*``; the development database URL is never
    used.
    """

    source = os.environ if env is None else env
    if source.get(DEV_KEY_REUSE_FLAG, "").strip() != "1":
        raise E2EConfigError(
            f"{DEV_KEY_REUSE_FLAG}=1 is required to reuse the local development key"
        )

    def _dev_key() -> str:
        settings = dev_settings if dev_settings is not None else Settings()
        api_key = settings.llm_api_key.strip()
        if not api_key:
            raise E2EConfigError("local development LLM_API_KEY is empty")
        return api_key

    return _build_config(
        source,
        api_key_getter=_dev_key,
        key_source=KEY_SOURCE_DEV_REUSE,
    )


def estimate_input_tokens(messages: Any) -> int:
    """Return a conservative upper bound, not a character count.

    The bound is the UTF-8 byte length of the serialized messages plus fixed
    per-message and JSON-envelope overhead. A byte-level BPE token cannot encode
    fewer than one byte, so this is intentionally an over-estimate. It may
    reject a safe request, but it cannot under-count the input.
    """

    if not isinstance(messages, list):
        raise BudgetExceeded("messages must be a list")
    try:
        serialized = json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise BudgetExceeded("messages are not JSON-serializable") from exc
    return len(serialized.encode("utf-8")) + 32 + (16 * len(messages))


@dataclass
class BudgetState:
    """Shared session budget state, optionally persisted across restarts.

    Create exactly one state per E2E session and pass the same object to every
    completion/gateway instance. ``begin_job`` resets only the per-job counter;
    ``requests_used`` is never reset by a new Gateway, Job or wrapper.

    With a ``ledger`` the counters are restored when a new runner process
    starts, so a restart cannot reset the session budget. The ledger write
    happens inside ``reserve()`` before the wrapped SDK client is called.
    """

    max_requests: int = MAX_REQUESTS
    max_input_tokens: int = MAX_INPUT_TOKENS
    max_output_tokens: int = MAX_OUTPUT_TOKENS
    max_calls_per_job: int = MAX_CALLS_PER_JOB
    requests_used: int = 0
    job_calls: int = 0
    current_job_id: str | None = None
    last_failed: bool = False
    ledger: BudgetLedger | None = None
    run_id: str | None = None
    _calls_by_job: dict[str, int] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if self.ledger is None:
            return
        if not self.run_id:
            raise E2EConfigError("run_id is required when a budget ledger is used")
        snapshot = self.ledger.load(self.run_id)
        self.requests_used = snapshot.requests_used
        self._calls_by_job = dict(snapshot.calls_by_job)
        if self.current_job_id is not None:
            self.job_calls = self._calls_by_job.get(self.current_job_id, 0)

    def begin_job(self, job_id: str) -> None:
        """Start a job scope without resetting the session-wide request count."""

        if not job_id:
            raise BudgetExceeded("job_id is required")
        if self.current_job_id != job_id:
            self.current_job_id = job_id
            self.job_calls = self._calls_by_job.get(job_id, 0)
            self.last_failed = False

    def end_job(self) -> None:
        self.current_job_id = None
        self.job_calls = 0

    def reserve(self, messages: Any, requested_max_tokens: Any = None) -> int:
        """Validate and reserve one request.

        All checks happen before the caller invokes the wrapped SDK client.
        The counters are incremented before the call so a timeout/401/403 also
        consumes the session budget.
        """

        if self.current_job_id is None:
            raise BudgetExceeded("begin_job() must be called before a request")
        if self.job_calls >= self.max_calls_per_job:
            raise BudgetExceeded("per-job model-call budget exhausted")
        if self.requests_used >= self.max_requests:
            raise BudgetExceeded("session request budget exhausted")
        input_tokens = estimate_input_tokens(messages)
        if input_tokens > self.max_input_tokens:
            raise BudgetExceeded("input token budget exceeded")
        if requested_max_tokens is None:
            output_tokens = self.max_output_tokens
        else:
            if isinstance(requested_max_tokens, bool) or not isinstance(
                requested_max_tokens, int
            ):
                raise BudgetExceeded("max_tokens must be an integer")
            if requested_max_tokens <= 0:
                raise BudgetExceeded("max_tokens must be positive")
            if requested_max_tokens > self.max_output_tokens:
                raise BudgetExceeded("output token budget exceeded")
            output_tokens = requested_max_tokens
        self.requests_used += 1
        self.job_calls += 1
        if self.ledger is not None:
            assert self.run_id is not None and self.current_job_id is not None
            self._calls_by_job[self.current_job_id] = self.job_calls
            # Persisted before the SDK client is called. If this fails the
            # exception propagates and no provider request is made.
            self.ledger.record(
                run_id=self.run_id,
                job_id=self.current_job_id,
                requests_used=self.requests_used,
                calls_by_job=self._calls_by_job,
                event={
                    "job_id": self.current_job_id,
                    "input_tokens_estimate": input_tokens,
                    "max_tokens": output_tokens,
                },
            )
        return output_tokens


class BudgetedCompletion:
    """Minimal OpenAI-client-shaped wrapper around a real or fake SDK client.

    The name reflects the harness-level budget wrapper; it is deliberately a
    client proxy so the production adapter remains unchanged.
    """

    def __init__(self, inner: Any, state: BudgetState) -> None:
        self._inner = inner
        self._state = state
        self.chat = SimpleNamespace(completions=_BudgetedCompletions(inner, state))


BudgetedClient = BudgetedCompletion


class _BudgetedCompletions:
    def __init__(self, inner: Any, state: BudgetState) -> None:
        self._inner = inner
        self._state = state

    def create(self, **kwargs: Any) -> Any:
        if kwargs.get("model") != FIXED_MODEL:
            raise BudgetExceeded(f"model must be {FIXED_MODEL}")
        requested = kwargs.get("max_tokens")
        if requested is None:
            requested = kwargs.get("max_completion_tokens")
        output_tokens = self._state.reserve(kwargs.get("messages"), requested)
        call_kwargs = dict(kwargs)
        call_kwargs["max_tokens"] = output_tokens
        call_kwargs.pop("max_completion_tokens", None)
        try:
            response = self._inner.chat.completions.create(**call_kwargs)
        except Exception:
            self._state.last_failed = True
            raise
        usage = getattr(response, "usage", None)
        completion_tokens = getattr(usage, "completion_tokens", None)
        if isinstance(completion_tokens, int) and completion_tokens > output_tokens:
            self._state.last_failed = True
            raise BudgetExceeded("provider returned more output tokens than the budget")
        return response


def e2e_settings(config: E2EConfig) -> Settings:
    """Explicit Settings for the harness; no .env and no normal LLM_* values."""

    return Settings(
        _env_file=None,
        database_url=config.database_url,
        database_url_migrator=config.admin_database_url,
        llm_enabled=True,
        llm_api_key=config.api_key,
        llm_base_url=FIXED_BASE_URL,
        llm_model=FIXED_MODEL,
    )


def build_completion(
    config: E2EConfig,
    state: BudgetState,
    *,
    inner_client: Any | None = None,
) -> DeepSeekCompletion:
    """Build the production adapter with a budgeted SDK client.

    ``inner_client`` exists for fake-provider tests. When omitted, an OpenAI
    SDK client is constructed with ``max_retries=0`` but no HTTP request is made
    until ``complete`` is called.
    """

    if (
        state.max_requests > config.max_requests
        or state.max_input_tokens > config.max_input_tokens
        or state.max_output_tokens > config.max_output_tokens
        or state.max_calls_per_job != MAX_CALLS_PER_JOB
    ):
        raise E2EConfigError("budget state exceeds the fixed E2E limits")
    settings = e2e_settings(config)
    inner = inner_client
    if inner is None:
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - dependency is installed
            raise E2EConfigError("openai SDK is not installed") from exc
        inner = OpenAI(
            api_key=config.api_key,
            base_url=FIXED_BASE_URL,
            max_retries=0,
        )
    return DeepSeekCompletion(settings, client=BudgetedCompletion(inner, state))


def verify_database_target(config: E2EConfig) -> dict[str, str | bool]:
    """Read-only identity and revision check before any E2E work.

    Both the application and administrator URLs must point at the configured
    isolated database. The application connection must not be the owner/
    superuser role used by development.
    """

    app_engine = create_engine(
        config.database_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5},
    )
    admin_engine = create_engine(
        config.admin_database_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5},
    )
    try:
        with app_engine.connect() as connection:
            app_row = connection.execute(
                text(
                    "SELECT current_database() AS db, current_user AS role, "
                    "r.rolsuper AS is_superuser "
                    "FROM pg_roles r WHERE r.rolname = current_user"
                )
            ).mappings().one()
        with admin_engine.connect() as connection:
            admin_db = connection.execute(text("SELECT current_database()")).scalar_one()
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
    finally:
        app_engine.dispose()
        admin_engine.dispose()

    if app_row["db"] != config.database_name or admin_db != config.database_name:
        raise E2EConfigError("connected database does not match the configured E2E database")
    if app_row["role"] == "rentmate" or app_row["is_superuser"]:
        raise E2EConfigError("E2E application connection must use a least-privilege role")
    if revision != E2E_ALEMBIC_REVISION:
        raise E2EConfigError(
            f"E2E database must be at {E2E_ALEMBIC_REVISION}, found {revision!r}"
        )
    return {
        "database": str(app_row["db"]),
        "app_role": str(app_row["role"]),
        "app_superuser": bool(app_row["is_superuser"]),
        "revision": str(revision),
    }


def prepare_single_attempt_job(session: Any, job_id: str) -> None:
    """Force one queued E2E Job to have ``max_attempts=1``.

    This is a harness-only setup step. It refuses to modify a Job that is
    already running/terminal, so it cannot silently change an in-flight Job.
    """

    result = session.execute(
        text(
            "UPDATE agent_jobs SET max_attempts = 1 "
            "WHERE id = :job_id AND status = 'queued'"
        ),
        {"job_id": job_id},
    )
    if result.rowcount != 1:
        raise E2EConfigError("E2E job is not queued; refusing to change max_attempts")


@dataclass(frozen=True)
class QueuedJobRow:
    """One row in the production claim order."""

    id: uuid.UUID
    created_at: datetime


def claimable_extract_jobs(session: Any, now: datetime) -> list[QueuedJobRow]:
    """Read the rows ``jobs.claim`` could choose, in its exact order.

    Read-only. Mirrors the production predicate (queued, or expired running
    lease with attempts left) and ``ORDER BY created_at``.
    """

    rows = (
        session.execute(
            text(
                """
                SELECT id, created_at
                FROM agent_jobs
                WHERE task_type = :task_type
                  AND (
                    (status = 'queued'
                     AND (next_attempt_at IS NULL OR next_attempt_at <= :now))
                    OR (status = 'running'
                        AND lease_expires_at < :now
                        AND attempt < max_attempts)
                  )
                ORDER BY created_at
                """
            ),
            {"task_type": E2E_TASK_TYPE, "now": now},
        )
        .mappings()
        .all()
    )
    return [QueuedJobRow(id=row["id"], created_at=row["created_at"]) for row in rows]


def choose_claim_target(rows: Sequence[QueuedJobRow], expected: uuid.UUID) -> None:
    """Fail unless ``expected`` is the single unambiguous next claim.

    The production claim has no id tie-breaker. Two jobs that share the oldest
    ``created_at`` cannot be claimed deterministically, so this refuses them
    instead of guessing.
    """

    if not rows:
        raise E2EConfigError("no claimable extract_material job exists")
    if rows[0].id != expected:
        raise E2EConfigError(
            "the next claimable job is not the requested E2E job; "
            "refusing a non-deterministic claim"
        )
    if len(rows) > 1 and rows[1].created_at == rows[0].created_at:
        raise E2EConfigError(
            "two claimable jobs share the oldest created_at; "
            "the production claim order is ambiguous"
        )


def assert_claim_target(session: Any, job_id: uuid.UUID, now: datetime) -> None:
    choose_claim_target(claimable_extract_jobs(session, now), job_id)


def assert_isolated_job_set(
    session: Any,
    job_ids: Sequence[uuid.UUID],
    now: datetime,
) -> None:
    """Require the E2E database to contain exactly the requested queued jobs.

    This is the H2 guard: the session runner passes explicit job ids, and this
    check proves that the production claim can only reach those jobs in the
    requested order.
    """

    expected = tuple(job_ids)
    if not expected:
        raise E2EConfigError("at least one E2E job id is required")
    if len(set(expected)) != len(expected):
        raise E2EConfigError("E2E job ids must be unique")
    rows = (
        session.execute(
            text(
                "SELECT id, task_type, target_type, status FROM agent_jobs "
                "WHERE task_type = :task_type"
            ),
            {"task_type": E2E_TASK_TYPE},
        )
        .mappings()
        .all()
    )
    known = {row["id"]: row for row in rows}
    for job_id in expected:
        row = known.get(job_id)
        if row is None:
            raise E2EConfigError(f"E2E job {job_id} does not exist")
        if row["target_type"] != "material":
            raise E2EConfigError(f"E2E job {job_id} is not a material job")
        if row["status"] != "queued":
            raise E2EConfigError(f"E2E job {job_id} is not queued")
    claimable = claimable_extract_jobs(session, now)
    if [row.id for row in claimable] != list(expected):
        raise E2EConfigError(
            "the claimable extract_material jobs are not exactly the requested "
            "E2E job set in order"
        )
    for first, second in zip(claimable, claimable[1:]):
        if first.created_at == second.created_at:
            raise E2EConfigError(
                "two claimable E2E jobs share a created_at; claim order is ambiguous"
            )


class RecordingGateway:
    """Test-side proxy that records the raw validated output of each call.

    It delegates to the production ``AgentGateway`` unchanged. The recording
    happens after the gateway returns, before the worker's evidence filter and
    persistence, so the model's own structured output stays auditable.
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.calls: list[dict[str, Any]] = []

    def execute(self, context: Any, *, renew: Any = None, job: Any = None) -> Any:
        result = self._inner.execute(context, renew=renew, job=job)
        output = getattr(result, "output", None)
        raw = output.model_dump(mode="json") if hasattr(output, "model_dump") else None
        self.calls.append(
            {
                "task_type": getattr(context, "task_type", None),
                "ok": getattr(result, "ok", None),
                "failure": getattr(result, "failure", None),
                "retryable": getattr(result, "retryable", None),
                "model": getattr(result, "model", None),
                "prompt_version": getattr(result, "prompt_version", None),
                "tokens_in": getattr(result, "tokens_in", None),
                "tokens_out": getattr(result, "tokens_out", None),
                "latency_ms": getattr(result, "latency_ms", None),
                "output": raw,
            }
        )
        return result

    def reset(self) -> None:
        self.calls.clear()


def write_evidence(
    path: Path | str,
    payload: Mapping[str, Any],
    *,
    secret: str | None = None,
) -> Path:
    """Atomically write an audit file, refusing to persist the API key."""

    target = Path(path)
    if not target.is_absolute():
        raise E2EConfigError("evidence path must be absolute")
    text_value = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    if secret and secret in text_value:
        raise E2EConfigError("refusing to write evidence containing the API key")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f"{target.name}.tmp")
    temporary.write_text(text_value, encoding="utf-8")
    os.replace(temporary, target)
    return target
