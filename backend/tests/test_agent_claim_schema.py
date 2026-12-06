"""Agent Claim source metadata: caller-only, not model-generated."""

import uuid
from datetime import datetime, timedelta, timezone

from app.modules.agent.commitments import (
    CommunicationVersionContext,
    FakeCommunicationSource,
    make_extract_commitments_handler,
)
from app.modules.agent.jobs import ClaimedJob
from app.modules.agent.llm import AgentResult
from app.modules.agent.schemas import CandidateLocator, Claim, Claims

_NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


def _claim(source_observation_id: uuid.UUID | None = None) -> Claim:
    return Claim(
        claim_type="condition",
        content="观察内容",
        excerpt="观察原文",
        locator=CandidateLocator(),
        relation_to_existing="uncertain",
        confidence=0.4,
        uncertainty_note="",
        source_observation_id=source_observation_id,
    )


class _Gateway:
    def __init__(self, claims: Claims) -> None:
        self.claims = claims

    def execute(
        self,
        _context: object,
        *,
        renew: object = None,
        job: object = None,
    ) -> AgentResult:
        del renew, job
        return AgentResult(
            ok=True,
            retryable=False,
            failure=None,
            candidates=(),
            output=self.claims,
        )


def _job(version_id: uuid.UUID) -> ClaimedJob:
    return ClaimedJob(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        task_type="extract_commitments",
        target_type="communication_version",
        target_id=version_id,
        status="running",
        attempt=1,
        max_attempts=3,
        worker_id="worker-test",
        lease_expires_at=_NOW + timedelta(minutes=5),
        started_at=_NOW,
        enqueue_key="test-key",
    )


def test_claim_source_is_caller_only_and_not_serialized() -> None:
    observation_id = uuid.uuid4()
    claim = _claim(observation_id)
    assert claim.source_observation_id == observation_id
    assert "source_observation_id" not in claim.model_dump()
    assert "source_observation_id" not in Claims(claims=[claim]).model_dump()

    parsed = Claim.model_validate(
        {
            "claim_type": "condition",
            "content": "观察内容",
            "excerpt": "观察原文",
            "locator": {},
            "relation_to_existing": "uncertain",
            "confidence": 0.4,
            "uncertainty_note": "",
            "source_observation_id": str(observation_id),
        }
    )
    assert parsed.source_observation_id == observation_id


def test_commitment_handler_clears_any_viewing_observation_source() -> None:
    version_id = uuid.uuid4()
    source = FakeCommunicationSource(
        {version_id: CommunicationVersionContext("沟通原文", (), ())}
    )
    handler = make_extract_commitments_handler(source, _Gateway(Claims(claims=[_claim(uuid.uuid4())])))
    result = handler(_job(version_id), {}, "", None)
    assert result.action == "success"
    assert isinstance(result.output, Claims)
    assert result.output.claims[0].source_observation_id is None


def test_claim_alignment_fields_are_optional_and_serialized_when_present() -> None:
    empty = _claim()
    assert empty.target_item_code is None
    assert empty.target_item_name is None
    assert empty.condition_label is None
    assert "target_item_code" not in empty.model_dump()
    assert "target_item_name" not in empty.model_dump()
    assert "condition_label" not in empty.model_dump()

    full = Claim(
        claim_type="commitment",
        content="月租 4200",
        excerpt="可以谈到 4200",
        locator=CandidateLocator(),
        relation_to_existing="new",
        confidence=0.8,
        uncertainty_note="",
        target_item_code="rent_monthly",
        target_item_name="月租金",
        condition_label="整租",
    )
    dumped = full.model_dump()
    assert dumped["target_item_code"] == "rent_monthly"
    assert dumped["target_item_name"] == "月租金"
    assert dumped["condition_label"] == "整租"

    partial = full.model_copy(update={"target_item_name": None, "condition_label": None})
    dumped = partial.model_dump()
    assert dumped["target_item_code"] == "rent_monthly"
    assert "target_item_name" not in dumped
    assert "condition_label" not in dumped


def test_alignment_fields_do_not_change_source_observation_caller_only_behavior() -> None:
    observation_id = uuid.uuid4()
    claim = Claim(
        claim_type="condition",
        content="采光良好",
        excerpt="采光良好",
        locator=CandidateLocator(),
        relation_to_existing="new",
        confidence=0.7,
        uncertainty_note="",
        source_observation_id=observation_id,
        target_item_name="采光",
    )
    dumped = claim.model_dump()
    assert dumped["target_item_name"] == "采光"
    assert "source_observation_id" not in dumped
