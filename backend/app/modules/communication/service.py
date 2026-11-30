"""Communication business rules as pure functions (no database access).

M06 has no state machine of its own; its contract rules that are
expressible without a database:

1. versions are append-only and immutable: creating a record makes v1,
   every append assigns current + 1 (phase-4 §3.6.2 UNIQUE(record_id,
   version_no), CHECK version_no >= 1; old rows are never UPDATEd — INV-06);
2. every create and every append enqueues one extract_commitments job, and
   old jobs are NOT recycled when a new version appears (M06 spec §7) —
   that orchestration lands in tier 2 with the enqueue port;
3. attachments attach through the M04 link service only; cross-plan
   attachments are rejected there (422) — also tier 2.
4. the extract_commitments enqueue key is a pure function of the version
   id (design doc §2.5), so it can be defined before the M06 migration.

Payload construction stays tier 2: the concrete keys are owned by M11
(design doc §8-C15) and must not be invented here.
"""

from uuid import UUID

FIRST_VERSION_NO = 1

# Both values are already reserved in app.db.checks (JOB_TASK_TYPES,
# JOB_TARGET_TYPES, JOB_TASK_TARGET_PAIRS) — no constraint change needed.
EXTRACT_COMMITMENTS_TASK_TYPE = "extract_commitments"
COMMUNICATION_VERSION_TARGET_TYPE = "communication_version"
_ENQUEUE_KEY_PREFIX = f"{EXTRACT_COMMITMENTS_TASK_TYPE}:{COMMUNICATION_VERSION_TARGET_TYPE}:"


def next_version_no(current_version_no: int) -> int:
    """Version number for the next appended version.

    current_version_no is the record's current maximum (>= 1). Callers pass
    the value read inside the same transaction that inserts the new version,
    so two concurrent appends cannot produce the same number.
    """
    if current_version_no < FIRST_VERSION_NO:
        raise ValueError("current_version_no must be >= 1")
    return current_version_no + 1


def extract_commitments_enqueue_key(version_id: UUID) -> str:
    """Idempotency key for one communication version's extraction job.

    Design doc §2.5: ``extract_commitments:communication_version:{version_id}``.
    The version UUID is naturally unique and the string is well under the
    String(200) column, so the (user_id, enqueue_key) unique constraint makes
    one version enqueue exactly once. A repeat append of an existing version
    is therefore a no-op without reusing/recycling old jobs.
    """
    return f"{_ENQUEUE_KEY_PREFIX}{version_id}"
