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
"""

FIRST_VERSION_NO = 1


def next_version_no(current_version_no: int) -> int:
    """Version number for the next appended version.

    current_version_no is the record's current maximum (>= 1). Callers pass
    the value read inside the same transaction that inserts the new version,
    so two concurrent appends cannot produce the same number.
    """
    if current_version_no < FIRST_VERSION_NO:
        raise ValueError("current_version_no must be >= 1")
    return current_version_no + 1
