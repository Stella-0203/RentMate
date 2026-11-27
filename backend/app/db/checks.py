"""CHECK expressions for the Sprint 0 tables.

Task and status codes come from ENUM_DICTIONARY_V1 section 12.
The task/target pairs are the full list in the phase-4 agent_jobs section.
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
