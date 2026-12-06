"""M10 comparison service (CMP-01 to CMP-09).

Configuration (CMP-01 to CMP-06) owns plans, dimensions and properties.
``generate`` (CMP-07) builds one immutable snapshot in the caller's
transaction, keyed by ``idempotency_key``/``request_hash``; snapshot rules
live in ``snapshot.py`` and the read-time stale derivation in ``stale.py``.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.domain.comparison_defaults import DEFAULT_COMPARISON_DIMENSIONS
from app.modules.archive.item_schemas import ComparisonInputState, EffectiveValueView
from app.modules.archive.items_service import comparison_input_state, effective_values
from app.modules.comparison import repo
from app.modules.comparison import snapshot as snapshot_builder
from app.modules.comparison import stale
from app.modules.comparison.models import ComparisonPlan, ComparisonResult
from app.modules.comparison.schemas import (
    ComparisonDimensionDTO,
    ComparisonDimensionInput,
    ComparisonPlanCreate,
    ComparisonPlanDTO,
    ComparisonPropertyAdd,
    GeneratedResultDTO,
    ResultCellDTO,
    ResultColumnDTO,
    ResultDTO,
    ResultList,
    ResultRowDTO,
    ResultSummaryDTO,
)
from app.modules.identity.schemas import CurrentUser
from app.modules.issue.service import IssueQuery
from app.modules.planning.queries import PlanQuery, RequirementQuery
from app.modules.planning.schemas import RequirementDTO
from app.modules.property.queries import PropertyQuery, PropertySummary
from app.shared.errors import AppError

_MISSING = "资源不存在"
_INVALID = "请求参数不正确"
_BUSY = "比较方案正在被其他请求修改，请稍后重试"
_GENERATING = "比较结果正在生成，请使用同一幂等键重试"


def _sqlstate(exc: Exception) -> str | None:
    """Return the SQLSTATE of the driver error wrapped by a SQLAlchemy exception."""
    state = getattr(getattr(exc, "orig", None), "sqlstate", None)
    return state if isinstance(state, str) else None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _overreach() -> AppError:
    return AppError("OVERREACH", _MISSING)


def _invalid(field: str, issue: str = "invalid") -> AppError:
    return AppError(
        "VALIDATION_FAILED",
        _INVALID,
        details=[{"field": field, "issue": issue}],
    )


@dataclass(frozen=True)
class ComparisonContext:
    """Read-only upstream context for a comparison plan.

    This is the M10-A boundary that proves M02/M03/M04/M09 can be consumed
    through public queries. It does not build a snapshot or calculate match.
    """

    comparison: ComparisonPlanDTO
    requirements: tuple[RequirementDTO, ...]
    properties: tuple[PropertySummary, ...]
    effective_values: tuple[EffectiveValueView, ...]
    open_issue_counts: dict[uuid.UUID, int]


def _plan_dto(db: Session, row: ComparisonPlan) -> ComparisonPlanDTO:
    return _plan_dto_with(
        row,
        repo.list_dimensions(db, row.id),
        repo.list_property_ids(db, row.id),
    )


def _plan_dto_with(
    row: ComparisonPlan,
    dimensions: list,
    property_ids: list[uuid.UUID],
) -> ComparisonPlanDTO:
    return ComparisonPlanDTO(
        id=row.id,
        plan_id=row.plan_id,
        name=row.name,
        dimensions=[
            ComparisonDimensionDTO(
                name=dimension.name,
                item_code=dimension.item_code,
                note=dimension.note,
                source=dimension.source,
                sort_order=dimension.sort_order,
            )
            for dimension in dimensions
        ],
        property_ids=property_ids,
    )


def _owned_comparison(
    db: Session, user: CurrentUser, comparison_id: uuid.UUID
) -> ComparisonPlan:
    row = repo.get_plan(db, comparison_id)
    if row is None:
        raise _overreach()
    PlanQuery.owned_summary(db, row.plan_id, user.id)
    return row


def _lock_comparison(db: Session, comparison_id: uuid.UUID) -> None:
    """Serialize writes on one comparison (CMP-04/05/06/07 share the key).

    The lock wait is bounded so a stuck writer surfaces as 409 instead of
    hanging the request. The caller's session (``get_db`` or the CMP-07
    route) rolls the transaction back after ``STATE_ILLEGAL``.
    """

    db.execute(text("SET LOCAL lock_timeout = '2s'"))
    try:
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"comparison:{comparison_id}"},
        )
    except OperationalError as exc:
        raise AppError("STATE_ILLEGAL", _BUSY) from exc


def _locked_comparison(
    db: Session, user: CurrentUser, comparison_id: uuid.UUID
) -> ComparisonPlan:
    _lock_comparison(db, comparison_id)
    try:
        row = repo.get_plan_for_update(db, comparison_id)
    except OperationalError as exc:
        if _sqlstate(exc) in {"40001", "55P03"}:
            # 40001: REPEATABLE READ cannot lock a row that a writer committed
            # after this transaction's snapshot was taken while it waited for
            # the advisory lock. 55P03: the bounded row-lock wait timed out.
            # Both are the documented 409 STATE_ILLEGAL path; never expose the
            # database error text or SQLSTATE to the caller.
            raise AppError("STATE_ILLEGAL", _BUSY) from exc
        raise
    if row is None:
        raise _overreach()
    PlanQuery.owned_summary(db, row.plan_id, user.id)
    return row


def _validate_property_ids(
    db: Session, user: CurrentUser, plan_id: uuid.UUID, property_ids: list[uuid.UUID]
) -> None:
    if len(set(property_ids)) != len(property_ids):
        raise _invalid("property_ids", "duplicate")
    owned = {summary.id for summary in PropertyQuery.list_for_plan(db, plan_id, user.id)}
    if any(property_id not in owned for property_id in property_ids):
        raise _invalid("property_ids", "cross_plan")


def _default_dimension_rows() -> list[dict[str, object]]:
    return [
        {
            "name": dimension.name,
            "item_code": dimension.item_code,
            "note": None,
            "source": "default",
            "sort_order": index,
        }
        for index, dimension in enumerate(DEFAULT_COMPARISON_DIMENSIONS, start=1)
    ]


def _default_signature() -> set[tuple[str, str | None]]:
    return {
        (dimension.name, dimension.item_code)
        for dimension in DEFAULT_COMPARISON_DIMENSIONS
    }


def _dimension_rows(
    dimensions: list[ComparisonDimensionInput],
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    seen: set[str] = set()
    defaults = _default_signature()
    for index, dimension in enumerate(dimensions, start=1):
        name = dimension.name.strip()
        if not name:
            raise _invalid("name", "required")
        if name in seen:
            raise _invalid("name", "duplicate")
        seen.add(name)
        if dimension.source == "default" and (name, dimension.item_code) not in defaults:
            raise _invalid("source", "default_mismatch")
        rows.append(
            {
                "name": name,
                "item_code": dimension.item_code,
                "note": dimension.note,
                "source": dimension.source,
                "sort_order": index,
            }
        )
    return rows


def list_plans(
    db: Session, user: CurrentUser, plan_id: uuid.UUID
) -> list[ComparisonPlanDTO]:
    PlanQuery.owned_summary(db, plan_id, user.id)
    rows = repo.list_plans(db, plan_id)
    plan_ids = [row.id for row in rows]
    dimensions = repo.dimensions_for_plans(db, plan_ids)
    property_ids = repo.property_ids_for_plans(db, plan_ids)
    return [
        _plan_dto_with(
            row,
            dimensions.get(row.id, []),
            property_ids.get(row.id, []),
        )
        for row in rows
    ]


def create_plan(
    db: Session,
    user: CurrentUser,
    plan_id: uuid.UUID,
    payload: ComparisonPlanCreate,
) -> ComparisonPlanDTO:
    PlanQuery.owned_summary(db, plan_id, user.id)
    name = payload.name.strip()
    if not name:
        raise _invalid("name", "required")
    _validate_property_ids(db, user, plan_id, payload.property_ids)

    row = repo.create_plan(
        db,
        plan_id=plan_id,
        created_by=user.id,
        name=name,
    )
    repo.replace_dimensions(db, row.id, _default_dimension_rows())
    # One transaction shares one database ``now()``; explicit timestamps keep
    # the requested order instead of falling back to the property UUID order.
    base = _now()
    for index, property_id in enumerate(payload.property_ids):
        repo.add_property(
            db, row.id, property_id, added_at=base + timedelta(microseconds=index)
        )
    return _plan_dto(db, row)


def get_plan(
    db: Session, user: CurrentUser, comparison_id: uuid.UUID
) -> ComparisonPlanDTO:
    return _plan_dto(db, _owned_comparison(db, user, comparison_id))


def replace_dimensions(
    db: Session,
    user: CurrentUser,
    comparison_id: uuid.UUID,
    dimensions: list[ComparisonDimensionInput],
) -> ComparisonPlanDTO:
    row = _locked_comparison(db, user, comparison_id)
    new_rows = _dimension_rows(dimensions)
    current_rows = [
        {
            "name": dimension.name,
            "item_code": dimension.item_code,
            "note": dimension.note,
            "source": dimension.source,
            "sort_order": dimension.sort_order,
        }
        for dimension in repo.list_dimensions(db, row.id)
    ]
    comparable = ("name", "item_code", "note", "source")
    changed = [
        tuple(row[field] for field in comparable) for row in current_rows
    ] != [tuple(item[field] for field in comparable) for item in new_rows]
    if changed:
        repo.replace_dimensions(db, row.id, new_rows)
        row.updated_at = _now()
    return _plan_dto(db, row)


def add_property(
    db: Session,
    user: CurrentUser,
    comparison_id: uuid.UUID,
    payload: ComparisonPropertyAdd,
) -> ComparisonPlanDTO:
    row = _locked_comparison(db, user, comparison_id)
    owned = {summary.id for summary in PropertyQuery.list_for_plan(db, row.plan_id, user.id)}
    if payload.property_id not in owned:
        PropertyQuery.owned_summary(db, payload.property_id, user.id)
        raise _invalid("property_id", "cross_plan")
    if repo.has_property(db, row.id, payload.property_id):
        raise _invalid("property_id", "duplicate")
    # Same clock as CMP-02 so a later single add always sorts after the batch.
    repo.add_property(db, row.id, payload.property_id, added_at=_now())
    return _plan_dto(db, row)


def remove_property(
    db: Session,
    user: CurrentUser,
    comparison_id: uuid.UUID,
    property_id: uuid.UUID,
) -> None:
    row = _locked_comparison(db, user, comparison_id)
    if repo.remove_property(db, row.id, property_id) == 0:
        raise _overreach()


def build_context(
    db: Session, user: CurrentUser, comparison_id: uuid.UUID
) -> ComparisonContext:
    row = _owned_comparison(db, user, comparison_id)
    property_ids = repo.list_property_ids(db, row.id)
    owned_properties = PropertyQuery.list_for_plan(db, row.plan_id, user.id)
    by_id = {summary.id: summary for summary in owned_properties}
    properties = tuple(by_id[property_id] for property_id in property_ids)
    values = tuple(effective_values(db, user, property_ids))
    issue_counts = {
        property_id: IssueQuery.open_count(db, property_id, user.id)
        for property_id in property_ids
    }
    return ComparisonContext(
        comparison=_plan_dto(db, row),
        requirements=RequirementQuery.for_plan(db, row.plan_id, user.id),
        properties=properties,
        effective_values=values,
        open_issue_counts=issue_counts,
    )


def _internal() -> AppError:
    return AppError("INTERNAL_ERROR", "系统繁忙")


def _validate_key(raw: str | None) -> str:
    key = (raw or "").strip()
    if not 8 <= len(key) <= 128:
        raise AppError(
            "VALIDATION_FAILED",
            _INVALID,
            details=[
                {
                    "field": "Idempotency-Key",
                    "issue": "required" if not key else "invalid",
                }
            ],
        )
    return key


def _dimension_dtos(db: Session, comparison_id: uuid.UUID) -> list[ComparisonDimensionDTO]:
    return [
        ComparisonDimensionDTO(
            name=row.name,
            item_code=row.item_code,
            note=row.note,
            source=row.source,
            sort_order=row.sort_order,
        )
        for row in repo.list_dimensions(db, comparison_id)
    ]


def _properties_for(
    db: Session,
    user: CurrentUser,
    plan_id: uuid.UUID,
    property_ids: list[uuid.UUID],
) -> tuple[PropertySummary, ...]:
    by_id = {
        summary.id: summary
        for summary in PropertyQuery.list_for_plan(db, plan_id, user.id)
    }
    if any(property_id not in by_id for property_id in property_ids):
        raise _internal()
    return tuple(by_id[property_id] for property_id in property_ids)


def _result_dto(result: ComparisonResult, reasons: list[str]) -> ResultDTO:
    snapshot = result.snapshot
    if not isinstance(snapshot, dict) or snapshot.get("version") != 1:
        raise _internal()
    try:
        columns = [
            ResultColumnDTO(
                property_id=row["id"],
                property_name=row["name"],
            )
            for row in snapshot["properties"]
        ]
        rows = [
            ResultRowDTO(
                dimension=ComparisonDimensionDTO(**row["dimension"]),
                condition_label=row.get("condition_label"),
                cells=[ResultCellDTO(**cell) for cell in row["cells"]],
            )
            for row in snapshot["rows"]
        ]
        open_issue_count = int(snapshot["open_issue_count"])
    except (KeyError, TypeError, ValueError) as exc:
        raise _internal() from exc
    return ResultDTO(
        id=result.id,
        comparison_id=result.comparison_plan_id,
        created_at=result.created_at,
        stale=bool(reasons),
        stale_reason=reasons,
        columns=columns,
        rows=rows,
        open_issue_count=open_issue_count,
    )


def _generated_dto(
    db: Session,
    user: CurrentUser,
    result: ComparisonResult,
    plan_row: ComparisonPlan,
    *,
    replayed: bool,
    requirements: tuple[RequirementDTO, ...] | None = None,
    item_states: list[ComparisonInputState] | None = None,
) -> GeneratedResultDTO:
    reasons = stale.stale_reasons(
        db,
        user,
        result,
        plan_row,
        requirements=requirements,
        item_states=item_states,
    )
    dto = _result_dto(result, reasons)
    return GeneratedResultDTO(**dto.model_dump(), replayed=replayed)


def generate(
    db: Session,
    user: CurrentUser,
    comparison_id: uuid.UUID,
    idempotency_key: str | None,
) -> GeneratedResultDTO:
    """Generate one immutable comparison snapshot (CMP-07, I1).

    The caller owns the transaction. All writes on this comparison share the
    advisory lock; a repeated key returns the existing row instead of
    recalculating. The partial unique index is the final concurrency guard.

    Transaction contract:
    - The caller must commit on success and roll back on any error; this
      function never commits.
    - API CMP-07 uses a dedicated session whose transaction is REPEATABLE
      READ. Direct service callers and future Worker callers must do the same
      *before the first SQL statement in that transaction* if they need the
      same cross-module read consistency.
    - Do not pre-read M02/M04 inputs or pre-lock the comparison/plan in the
      same transaction; this function acquires the advisory lock first and
      then the comparison row lock (advisory -> row).
    - Retry with the same idempotency key after rollback. A committed replay
      returns ``replayed=True``; the unique index is the final guard.
    - Under REPEATABLE READ a concurrent same-key request that committed after
      this transaction's snapshot cannot be replayed from here: it fails with
      ``STATE_ILLEGAL`` (409) instead of surfacing the unique violation, and
      the retry replays it.
    """

    key = _validate_key(idempotency_key)
    plan_row = _locked_comparison(db, user, comparison_id)
    digest = snapshot_builder.request_hash(user.id, comparison_id)

    existing = repo.get_result_by_key(db, user.id, key)
    if existing is not None:
        if existing.request_hash != digest:
            raise AppError("STATE_ILLEGAL", "幂等键已用于其他比较方案")
        return _generated_dto(
            db, user, existing, plan_row, replayed=True
        )

    property_ids = repo.list_property_ids(db, comparison_id)
    if len(property_ids) < 2:
        raise _invalid("property_ids", "min_two")
    dimensions = _dimension_dtos(db, comparison_id)
    properties = _properties_for(db, user, plan_row.plan_id, property_ids)
    requirements = RequirementQuery.for_plan(db, plan_row.plan_id, user.id)
    now = _now()
    values = tuple(effective_values(db, user, property_ids))
    states = comparison_input_state(db, user, property_ids)
    open_issue_count = sum(
        IssueQuery.open_count(db, property_id, user.id)
        for property_id in property_ids
    )
    built = snapshot_builder.build_snapshot(
        dimensions=dimensions,
        properties=properties,
        requirements=requirements,
        values=values,
        input_states=states,
        open_issue_count=open_issue_count,
        dimensions_updated_at=plan_row.updated_at,
    )

    result = ComparisonResult(
        id=uuid.uuid4(),
        comparison_plan_id=comparison_id,
        created_by=user.id,
        input_fingerprint=built.input_fingerprint,
        snapshot=built.snapshot,
        snapshot_version=snapshot_builder.SNAPSHOT_VERSION,
        stale_at=None,
        stale_reason=None,
        idempotency_key=key,
        request_hash=digest,
        created_at=now,
    )
    try:
        with db.begin_nested():
            repo.insert_result(db, result)
    except IntegrityError as exc:
        # A concurrent request with the same key committed after our initial
        # lookup. The savepoint keeps the outer transaction usable.
        existing = repo.get_result_by_key(db, user.id, key)
        if existing is None:
            if _sqlstate(exc) == "23505":
                # REPEATABLE READ cannot see the winner's row, so the re-query
                # above finds nothing. The winner exists: report the contract's
                # conflict code; retrying with the same key replays it.
                raise AppError("STATE_ILLEGAL", _GENERATING) from exc
            raise
        if existing.request_hash != digest:
            raise AppError("STATE_ILLEGAL", "幂等键已用于其他比较方案") from exc
        return _generated_dto(
            db, user, existing, plan_row, replayed=True
        )

    return _generated_dto(
        db,
        user,
        result,
        plan_row,
        replayed=False,
    )


def list_results(
    db: Session, user: CurrentUser, comparison_id: uuid.UUID
) -> ResultList:
    plan_row = _owned_comparison(db, user, comparison_id)
    requirements = RequirementQuery.for_plan(db, plan_row.plan_id, user.id)
    results = repo.list_results(db, comparison_id)
    snapshot_properties = {
        result.id: stale.snapshot_property_ids(result.snapshot)
        for result in results
    }
    union: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    for property_ids in snapshot_properties.values():
        for property_id in property_ids:
            if property_id not in seen:
                seen.add(property_id)
                union.append(property_id)
    states = comparison_input_state(db, user, union)
    states_by_property = {state.property_id: state for state in states}
    items = []
    for result in results:
        property_ids = snapshot_properties[result.id]
        reasons = stale.stale_reasons(
            db,
            user,
            result,
            plan_row,
            requirements=requirements,
            item_states=[states_by_property[property_id] for property_id in property_ids],
        )
        items.append(
            ResultSummaryDTO(
                id=result.id,
                created_at=result.created_at,
                stale=bool(reasons),
                stale_reason=reasons,
            )
        )
    return ResultList(items=items)


def get_result(
    db: Session, user: CurrentUser, result_id: uuid.UUID
) -> ResultDTO:
    result = repo.get_result(db, result_id)
    if result is None:
        raise _overreach()
    plan_row = _owned_comparison(db, user, result.comparison_plan_id)
    requirements = RequirementQuery.for_plan(db, plan_row.plan_id, user.id)
    reasons = stale.stale_reasons(
        db,
        user,
        result,
        plan_row,
        requirements=requirements,
    )
    return _result_dto(result, reasons)


__all__ = [
    "ComparisonContext",
    "add_property",
    "build_context",
    "create_plan",
    "generate",
    "get_plan",
    "get_result",
    "list_plans",
    "list_results",
    "remove_property",
    "replace_dimensions",
]
