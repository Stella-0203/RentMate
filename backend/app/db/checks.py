"""CHECK expressions shared by the ORM models.

Sprint 0 task codes come from ENUM_DICTIONARY_V1 section 12.
The four Sprint 2 tables use the phase-4 constraint lists. Comparisons use
IS NULL / IS NOT NULL so a CHECK cannot pass on UNKNOWN.
"""

USER_ROLE_CHECK = "role IN ('user', 'admin')"
USER_STATUS_CHECK = "status IN ('active', 'disabled')"

JOB_TASK_TYPES = (
    "extract_material",
    "extract_commitments",
    "organize_observation",
    "extract_contract_items",
    "summarize_comparison",
    "cleanup_material_file",
    "suggest_issues",
)

JOB_TARGET_TYPES = (
    "material",
    "communication_version",
    "viewing_record",
    "verification_task",
    "comparison_result",
    "property",
)

JOB_STATUSES = (
    "queued",
    "running",
    "succeeded",
    "failed",
    "needs_manual",
    "cancelled",
)

JOB_TASK_TARGET_PAIRS = (
    ("extract_material", "material"),
    ("extract_commitments", "communication_version"),
    ("organize_observation", "viewing_record"),
    ("extract_contract_items", "verification_task"),
    ("summarize_comparison", "comparison_result"),
    ("cleanup_material_file", "material"),
    ("suggest_issues", "property"),
)


def _sql_in(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


JOB_TASK_TYPE_CHECK = _sql_in("task_type", JOB_TASK_TYPES)
JOB_TARGET_TYPE_CHECK = _sql_in("target_type", JOB_TARGET_TYPES)
JOB_STATUS_CHECK = _sql_in("status", JOB_STATUSES)
JOB_TASK_TARGET_CHECK = (
    "("
    + " OR ".join(
        f"(task_type = '{task_type}' AND target_type = '{target_type}')"
        for task_type, target_type in JOB_TASK_TARGET_PAIRS
    )
    + ")"
)
JOB_ATTEMPT_CHECK = "attempt >= 0 AND max_attempts >= 1 AND attempt <= max_attempts"
JOB_RUNNING_LEASE_CHECK = (
    "status <> 'running' OR (worker_id IS NOT NULL AND lease_expires_at IS NOT NULL)"
)
JOB_TERMINAL_FINISHED_CHECK = (
    "status NOT IN ('succeeded', 'failed', 'cancelled') OR finished_at IS NOT NULL"
)

if tuple(task_type for task_type, _target in JOB_TASK_TARGET_PAIRS) != JOB_TASK_TYPES:
    raise RuntimeError("job task/target pairs must list every task type once")
if set(JOB_TARGET_TYPES) != {target for _task, target in JOB_TASK_TARGET_PAIRS}:
    raise RuntimeError("job target types do not match the task/target pairs")

REQUIREMENT_CONSTRAINT_TYPES = ("hard", "preference")
REQUIREMENT_STATUSES = ("active", "shelved", "deleted")
PROPERTY_STATUSES = ("to_learn", "considering", "abandoned", "signed")
MATERIAL_TYPES = ("text", "pdf", "word", "image", "other")
MATERIAL_ORIGINS = ("upload", "communication", "viewing", "contract", "other")
MATERIAL_PARSE_STATUSES = ("pending", "parsed", "parse_failed", "extraction_failed", "stored")
MATERIAL_LINK_TARGET_TYPES = (
    "property",
    "communication",
    "viewing_record",
    "viewing_observation",
    "verification_task",
    "issue",
)

REQUIREMENT_CONSTRAINT_TYPE_CHECK = _sql_in("constraint_type", REQUIREMENT_CONSTRAINT_TYPES)
REQUIREMENT_STATUS_CHECK = _sql_in("status", REQUIREMENT_STATUSES)
REQUIREMENT_IMPORTANCE_CHECK = "importance IS NULL OR (importance BETWEEN 1 AND 3)"
REQUIREMENT_DELETED_CHECK = "(status = 'deleted') = (deleted_at IS NOT NULL)"

PROPERTY_STATUS_CHECK = _sql_in("status", PROPERTY_STATUSES)

MATERIAL_TYPE_CHECK = _sql_in("material_type", MATERIAL_TYPES)
MATERIAL_ORIGIN_CHECK = _sql_in("origin", MATERIAL_ORIGINS)
MATERIAL_PARSE_STATUS_CHECK = _sql_in("parse_status", MATERIAL_PARSE_STATUSES)
MATERIAL_ACTIVE_CONTENT_CHECK = (
    "deleted_at IS NOT NULL OR content_text IS NOT NULL OR storage_key IS NOT NULL"
)
MATERIAL_TOMBSTONE_CONTENT_CHECK = (
    "deleted_at IS NULL OR (content_text IS NULL AND parsed_text IS NULL AND storage_key IS NULL)"
)

MATERIAL_LINK_TARGET_TYPE_CHECK = _sql_in("target_type", MATERIAL_LINK_TARGET_TYPES)

COMMUNICATION_CHANNELS = ("wechat", "phone", "offline", "other")
COMMUNICATION_CHANGE_TYPES = ("create", "append", "edit")
COMMUNICATION_CHANNEL_CHECK = "channel IS NULL OR " + _sql_in("channel", COMMUNICATION_CHANNELS)
COMMUNICATION_CURRENT_VERSION_NO_CHECK = "current_version_no >= 1"
COMMUNICATION_VERSION_NO_CHECK = "version_no >= 1"
COMMUNICATION_CHANGE_TYPE_CHECK = _sql_in("change_type", COMMUNICATION_CHANGE_TYPES)

ISSUE_STATUSES = ("tracking", "resolved", "closed_unresolved")
ISSUE_ORIGINS = ("manual", "viewing", "verification", "claim")
ISSUE_LINK_TARGET_TYPES = (
    "information_item",
    "material",
    "viewing_record",
    "extracted_claim",
    "verification_item",
)
ISSUE_STATUS_CHECK = _sql_in("status", ISSUE_STATUSES)
ISSUE_ORIGIN_CHECK = _sql_in("origin", ISSUE_ORIGINS)
ISSUE_RESOLVED_AT_CHECK = "((status = 'resolved') = (resolved_at IS NOT NULL))"
ISSUE_CLOSED_AT_CHECK = "((status = 'closed_unresolved') = (closed_at IS NOT NULL))"
ISSUE_LINK_TARGET_TYPE_CHECK = _sql_in("target_type", ISSUE_LINK_TARGET_TYPES)

CLAIM_SOURCE_TYPES = ("communication", "viewing_observation")
CLAIM_TYPES = ("condition", "commitment", "open_question")
CLAIM_DISPOSITIONS = (
    "pending",
    "archived",
    "issue_created",
    "issue_linked",
    "kept",
    "ignored",
)
CLAIM_SOURCE_TYPE_CHECK = _sql_in("source_type", CLAIM_SOURCE_TYPES)
CLAIM_CARRIER_CHECK = (
    "(source_type = 'communication' AND communication_version_id IS NOT NULL"
    " AND viewing_observation_id IS NULL)"
    " OR (source_type = 'viewing_observation' AND viewing_observation_id IS NOT NULL"
    " AND communication_version_id IS NULL)"
)
CLAIM_TYPE_CHECK = _sql_in("claim_type", CLAIM_TYPES)
CLAIM_DISPOSITION_CHECK = _sql_in("disposition", CLAIM_DISPOSITIONS)
CLAIM_DISPOSITION_REFERENCE_CHECK = (
    "(disposition = 'archived' AND resulting_item_id IS NOT NULL"
    " AND resulting_assertion_id IS NOT NULL AND resulting_issue_id IS NULL)"
    " OR (disposition IN ('issue_created', 'issue_linked') AND resulting_issue_id IS NOT NULL"
    " AND resulting_item_id IS NULL AND resulting_assertion_id IS NULL)"
    " OR (disposition IN ('pending', 'kept', 'ignored') AND resulting_item_id IS NULL"
    " AND resulting_assertion_id IS NULL AND resulting_issue_id IS NULL)"
)
CLAIM_DISPOSED_CHECK = (
    "disposition = 'pending' OR (disposed_by IS NOT NULL AND disposed_at IS NOT NULL)"
)
CLAIM_CONFIDENCE_CHECK = "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)"

VERIFICATION_ITEM_CODES = (
    "rent",
    "deposit",
    "payment_cycle",
    "other_fees",
    "lease_term",
    "handover",
    "repair",
    "usage_limit",
    "early_exit",
    "deposit_refund",
)
VERIFICATION_ARCHIVE_LINK_STATUSES = ("unlinked", "linked")
VERIFICATION_TEXT_MATCHES = ("match", "mismatch", "undetermined")
VERIFICATION_DISPOSITIONS = ("pending", "accepted", "modified", "ignored")
VERIFICATION_CLOSED_REASONS = ("user_recheck",)

VERIFICATION_TASK_CLOSED_PAIR_CHECK = "(closed_at IS NULL) = (closed_reason IS NULL)"
VERIFICATION_TASK_COMPLETED_CLOSED_CHECK = "completed_at IS NULL OR closed_at IS NULL"
VERIFICATION_TASK_CLOSED_REASON_CHECK = _sql_in(
    "closed_reason", VERIFICATION_CLOSED_REASONS
)
VERIFICATION_TASK_SUPERSEDES_SELF_CHECK = (
    "supersedes_task_id IS NULL OR supersedes_task_id <> id"
)

VERIFICATION_ITEM_CODE_CHECK = _sql_in("item_code", VERIFICATION_ITEM_CODES)
VERIFICATION_ARCHIVE_LINK_STATUS_CHECK = _sql_in(
    "archive_link_status", VERIFICATION_ARCHIVE_LINK_STATUSES
)
VERIFICATION_ARCHIVE_LINK_ID_CHECK = (
    "(archive_link_status = 'unlinked') = (archive_item_id IS NULL)"
)
VERIFICATION_ARCHIVE_LINK_SNAPSHOT_CHECK = (
    "(archive_link_status = 'unlinked') = (archive_value_snapshot IS NULL)"
)
VERIFICATION_UNLINKED_TEXT_MATCH_CHECK = (
    "archive_link_status = 'linked' OR text_match IS NULL"
)
VERIFICATION_TEXT_MATCH_CHECK = _sql_in("text_match", VERIFICATION_TEXT_MATCHES)
VERIFICATION_DISPOSITION_CHECK = _sql_in("disposition", VERIFICATION_DISPOSITIONS)
VERIFICATION_FOUND_EXCERPT_CHECK = "found = false OR excerpt IS NOT NULL"
VERIFICATION_DISPOSED_CHECK = (
    "disposition = 'pending' OR (disposed_by IS NOT NULL AND disposed_at IS NOT NULL)"
)

ITEM_CONFIRM_STATUSES = ("pending", "confirmed", "recheck", "excluded")
ITEM_EXCLUSION_STATUSES = ("pending", "confirmed")
ASSERTION_SOURCE_TYPES = ("material", "communication", "viewing_observation", "manual")
ASSERTION_SOURCE_STATUSES = ("available", "deleted")
HISTORY_EVENT_TYPES = (
    "created",
    "confirmed",
    "modified",
    "recheck_entered",
    "recheck_resolved",
    "excluded",
    "restored",
    "difference_opened",
    "difference_resolved",
    "condition_split",
    "source_deleted",
    "source_revised",
)
HISTORY_ACTOR_TYPES = ("user", "system", "agent")
DIFFERENCE_STATUSES = ("open", "resolved")
DIFFERENCE_RESOLUTIONS = ("keep_baseline", "adopt_new", "split_conditions")
DIFFERENCE_ROLES = ("baseline", "challenger", "additional")

ITEM_CONFIRM_STATUS_CHECK = _sql_in("confirm_status", ITEM_CONFIRM_STATUSES)
ITEM_EXCLUSION_STATUS_CHECK = (
    "status_before_exclusion IS NULL OR " + _sql_in("status_before_exclusion", ITEM_EXCLUSION_STATUSES)
)
ITEM_PENDING_BASELINE_CHECK = "confirm_status <> 'pending' OR baseline_assertion_id IS NULL"
ITEM_CONFIRMED_BASELINE_CHECK = (
    "confirm_status NOT IN ('confirmed', 'recheck') OR baseline_assertion_id IS NOT NULL"
)
ITEM_EXCLUDED_PRIOR_CHECK = "confirm_status <> 'excluded' OR status_before_exclusion IS NOT NULL"
ITEM_GROUP_CHECK = "group_id IS NULL OR condition_label IS NOT NULL"
ITEM_VALUE_CHECK = "num_nonnulls(value_text, value_num, value_bool) <= 1"
ITEM_BASELINE_VALUE_CHECK = "num_nonnulls(baseline_value_text, baseline_value_num, baseline_value_bool) <= 1"

ASSERTION_SOURCE_TYPE_CHECK = _sql_in("source_type", ASSERTION_SOURCE_TYPES)
ASSERTION_SOURCE_STATUS_CHECK = _sql_in("source_status", ASSERTION_SOURCE_STATUSES)
ASSERTION_CARRIER_CHECK = (
    "(source_type = 'material' AND material_id IS NOT NULL"
    " AND communication_version_id IS NULL AND viewing_observation_id IS NULL)"
    " OR (source_type = 'communication' AND communication_version_id IS NOT NULL"
    " AND material_id IS NULL AND viewing_observation_id IS NULL)"
    " OR (source_type = 'viewing_observation' AND viewing_observation_id IS NOT NULL"
    " AND material_id IS NULL AND communication_version_id IS NULL)"
    " OR (source_type = 'manual' AND material_id IS NULL"
    " AND communication_version_id IS NULL AND viewing_observation_id IS NULL)"
)
ASSERTION_EXCERPT_CHECK = "source_type = 'manual' OR source_status = 'deleted' OR excerpt IS NOT NULL"
ASSERTION_CONTENT_CHECK = "num_nonnulls(content_text, content_num, content_bool) <= 1"
ASSERTION_REVISION_CHECK = "revision_of IS DISTINCT FROM id AND superseded_by IS DISTINCT FROM id"

HISTORY_EVENT_CHECK = _sql_in("event_type", HISTORY_EVENT_TYPES)
HISTORY_ACTOR_CHECK = _sql_in("actor_type", HISTORY_ACTOR_TYPES)

DIFFERENCE_STATUS_CHECK = _sql_in("status", DIFFERENCE_STATUSES)
DIFFERENCE_RESOLUTION_CHECK = "resolution_type IS NULL OR " + _sql_in("resolution_type", DIFFERENCE_RESOLUTIONS)
DIFFERENCE_OPEN_CHECK = (
    "(status = 'open' AND resolved_at IS NULL AND resolution_type IS NULL)"
    " OR (status = 'resolved' AND resolved_at IS NOT NULL AND resolution_type IS NOT NULL)"
)
DIFFERENCE_ROLE_CHECK = _sql_in("role", DIFFERENCE_ROLES)

COMPARISON_DIMENSION_SOURCES = ("default", "custom")
COMPARISON_DIMENSION_SOURCE_CHECK = _sql_in("source", COMPARISON_DIMENSION_SOURCES)
COMPARISON_SORT_ORDER_CHECK = "sort_order >= 0"
COMPARISON_SNAPSHOT_CHECK = "jsonb_typeof(snapshot) = 'object'"
COMPARISON_IDEMPOTENCY_PAIR_CHECK = "(idempotency_key IS NULL) = (request_hash IS NULL)"
