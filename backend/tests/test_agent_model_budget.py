"""Hard per-Job model-call budget tests. No network and no database."""

from types import SimpleNamespace

from app.core.settings import Settings
from app.modules.agent.budget import ModelCallBudget
from app.modules.agent.gateway import AgentGateway, FakeMaterialModel
from app.modules.agent.llm import (
    FAILURE_BUDGET,
    FAILURE_SCHEMA,
    AgentContext,
)

_DATABASE_URL = "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate"
_JOB = SimpleNamespace(id="job-1")


def _settings(max_calls: int = 1) -> Settings:
    return Settings(
        _env_file=None,
        database_url=_DATABASE_URL,
        llm_enabled=True,
        llm_api_key="test-key",
        llm_model="fake-model",
        llm_max_calls_per_job=max_calls,
    )


def _candidate() -> dict[str, object]:
    return {
        "target_item_code": "rent_monthly",
        "name": "月租金",
        "category": "cost",
        "nature": "fact",
        "value": {"text": "4500元/月", "number": 4500, "unit": "元/月"},
        "excerpt": "月租金4500元",
        "locator": {"page": 1, "char_start": 0, "char_end": 8},
        "relation_to_existing": "new",
        "confidence": 0.8,
        "uncertainty_note": "",
    }


def _context() -> AgentContext:
    return AgentContext(task_type="extract_material", text="材料里写月租金4500元")


def _broken() -> dict[str, object]:
    return {"candidates": [{"name": "月租金"}]}


def test_default_gateway_budget_is_one_and_blocks_schema_repair() -> None:
    model = FakeMaterialModel([_broken(), {"candidates": [_candidate()]}])
    gateway = AgentGateway(_settings(1), model)

    result = gateway.execute(_context())

    # The first invalid response stays the primary reason; the budget refusal
    # is recorded as the boundary that prevented the automatic repair call.
    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert result.primary_failure == FAILURE_SCHEMA
    assert result.repair_blocked_by == FAILURE_BUDGET
    assert result.repair_blocked_by_budget is True
    assert result.repair_attempted is True
    assert result.retryable is False
    assert result.tokens_in is None
    assert len(model.calls) == 1


def test_configured_budget_two_allows_exactly_one_repair() -> None:
    model = FakeMaterialModel([_broken(), {"candidates": [_candidate()]}])
    gateway = AgentGateway(_settings(2), model)

    result = gateway.execute(_context())

    assert result.ok is True
    assert len(model.calls) == 2


def test_repair_alone_cannot_bypass_the_budget() -> None:
    model = FakeMaterialModel(
        [
            _broken(),
            _broken(),
            {"candidates": [_candidate()]},
        ]
    )
    gateway = AgentGateway(_settings(2), model)

    result = gateway.execute(_context())

    assert result.ok is False
    assert result.failure == FAILURE_SCHEMA
    assert len(model.calls) == 2


def test_a_shared_budget_is_consumed_across_execute_calls() -> None:
    shared = ModelCallBudget(1)
    model = FakeMaterialModel(
        [
            {"candidates": [_candidate()]},
            {"candidates": [_candidate()]},
        ]
    )
    gateway = AgentGateway(
        _settings(1),
        model,
        budget_factory=lambda _job: shared,
    )

    first = gateway.execute(_context(), job=_JOB)
    second = gateway.execute(_context(), job=_JOB)

    assert first.ok is True
    assert second.ok is False
    assert second.failure == FAILURE_BUDGET
    assert len(model.calls) == 1


def test_exhausted_budget_never_calls_the_model() -> None:
    shared = ModelCallBudget(1)
    shared.reserve()
    model = FakeMaterialModel([{"candidates": [_candidate()]}])
    gateway = AgentGateway(
        _settings(1),
        model,
        budget_factory=lambda _job: shared,
    )

    result = gateway.execute(_context(), job=_JOB)

    assert result.ok is False
    assert result.failure == FAILURE_BUDGET
    assert result.retryable is False
    assert model.calls == []


def test_budget_failure_does_not_leak_into_a_new_job() -> None:
    budgets = {
        "job-1": ModelCallBudget(1),
        "job-2": ModelCallBudget(1),
    }
    model = FakeMaterialModel(
        [
            {"candidates": [_candidate()]},
            {"candidates": [_candidate()]},
        ]
    )
    gateway = AgentGateway(
        _settings(1),
        model,
        budget_factory=lambda job: budgets[job.id],
    )

    first = gateway.execute(_context(), job=SimpleNamespace(id="job-1"))
    second = gateway.execute(_context(), job=SimpleNamespace(id="job-2"))

    assert first.ok is True
    assert second.ok is True
    assert len(model.calls) == 2
