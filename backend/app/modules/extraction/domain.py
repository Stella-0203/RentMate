"""Pure current-round rules for ExtractedClaim.

M07-A deliberately does not read M05/M06/M11. The caller supplies one source
view and candidate job rows; this module only decides which succeeded job is
the current round. A queued/running/failed job never replaces an older
successful round.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

SourceType = Literal["communication", "viewing_observation"]
_TASK_TYPE = {
    "communication": "extract_commitments",
    "viewing_observation": "organize_observation",
}
_TARGET_TYPE = {
    "communication": "communication_version",
    "viewing_observation": "viewing_record",
}
_SUCCEEDED = "succeeded"


@dataclass(frozen=True)
class ClaimSource:
    """The source context needed to identify a claim round.

    communication: source_id is the communication record id; current_version_id
    is the record's current version id.
    viewing_observation: source_id is the viewing record id; current_version_id
    must be None.
    """

    source_type: SourceType
    property_id: uuid.UUID
    source_id: uuid.UUID
    current_version_id: uuid.UUID | None = None

    def __post_init__(self) -> None:
        if self.source_type not in _TASK_TYPE:
            raise ValueError(f"unsupported claim source_type: {self.source_type}")
        if self.source_type == "communication":
            if self.current_version_id is None:
                raise ValueError("communication source requires current_version_id")
        elif self.current_version_id is not None:
            raise ValueError("viewing source must not carry current_version_id")


@dataclass(frozen=True)
class JobRound:
    """A job-shaped value supplied by the caller; this is not an ORM model."""

    id: uuid.UUID
    property_id: uuid.UUID
    task_type: str
    target_type: str
    target_id: uuid.UUID
    status: str
    created_at: datetime
    finished_at: datetime | None = None


class ClaimRoundQuery:
    """Pure current-round selection."""

    @staticmethod
    def current_job(source: ClaimSource, candidates: list[JobRound] | tuple[JobRound, ...]) -> JobRound | None:
        """Return the latest successful job for this exact source, if any."""
        expected_task = _TASK_TYPE[source.source_type]
        expected_target = _TARGET_TYPE[source.source_type]
        if source.source_type == "communication":
            expected_target_id = source.current_version_id
        else:
            expected_target_id = source.source_id
        eligible = [
            job
            for job in candidates
            if job.property_id == source.property_id
            and job.task_type == expected_task
            and job.target_type == expected_target
            and job.target_id == expected_target_id
            and job.status == _SUCCEEDED
        ]
        if not eligible:
            return None
        return max(
            eligible,
            key=lambda job: (
                job.finished_at or job.created_at,
                job.created_at,
                str(job.id),
            ),
        )


# M07-D1 pure alignment/eligibility are hosted in alignment.py; re-export the
# public domain names here for callers that already use extraction.domain.
from app.modules.extraction.alignment import (  # noqa: E402
    ClaimAligner,
    derive_claim_eligibility,
)
