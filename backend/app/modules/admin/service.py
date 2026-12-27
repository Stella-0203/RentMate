"""M12 admin application service.

Authorization is enforced at the router by ``require_admin`` and repeated
here defensively. Job data is read only through M11's ``admin_queries``.
"""

from sqlalchemy.orm import Session

from app.modules.admin import repo
from app.modules.admin.schemas import (
    AdminJobPageDTO,
    AdminJobSummaryDTO,
    AdminOverviewDTO,
    JobHealthDTO,
    MaterialHealthDTO,
)
from app.modules.agent.admin_queries import count_admin_jobs_by_status, list_admin_jobs
from app.modules.identity.schemas import CurrentUser
from app.shared.errors import AppError

_MISSING = "资源不存在"

_ERROR_SUMMARIES: dict[str, str] = {
    "timeout": "模型调用超时",
    "rate_limited": "模型调用被限流",
    "server_error": "模型服务异常",
    "unauthorized": "模型鉴权失败",
    "forbidden": "模型访问被拒绝",
    "config": "模型配置异常",
    "schema": "模型输出格式无效",
    "unsupported_task": "不支持的任务类型",
    "handler_error": "任务处理异常",
    "target_invalid": "任务目标已失效",
    "cleanup_target_invalid": "清理目标已失效",
    "model_call_budget_exhausted": "模型调用预算已用尽",
    "model_call_budget_unavailable": "模型调用预算不可用",
    "authorization_invalid": "智能识别授权已失效",
    "authorization_mismatch": "授权内容已变化，请重新授权",
    "input_too_large": "输入内容超过长度限制",
}


def _require_admin(actor: CurrentUser) -> None:
    if actor.role != "admin":
        raise AppError("OVERREACH", _MISSING)


def error_summary(error_code: str | None) -> str | None:
    """Map a stored code to a fixed safe label; never pass raw errors through."""

    if error_code is None:
        return None
    return _ERROR_SUMMARIES.get(error_code, "任务失败")


def overview(db: Session, actor: CurrentUser) -> AdminOverviewDTO:
    _require_admin(actor)
    materials = repo.material_health(db)
    job_counts = count_admin_jobs_by_status(db)
    return AdminOverviewDTO(
        plans=repo.count_plans(db),
        properties=repo.count_properties(db),
        materials=MaterialHealthDTO(
            pending=materials.pending,
            failed=materials.failed,
        ),
        jobs=JobHealthDTO(
            queued=job_counts.get("queued", 0),
            running=job_counts.get("running", 0),
            failed=job_counts.get("failed", 0),
            needs_manual=job_counts.get("needs_manual", 0),
        ),
    )


def list_jobs(
    db: Session,
    actor: CurrentUser,
    *,
    status: str | None,
    task_type: str | None,
    page: int,
    size: int,
) -> AdminJobPageDTO:
    _require_admin(actor)
    result = list_admin_jobs(
        db,
        status=status,
        task_type=task_type,
        page=page,
        size=size,
    )
    items = [
        AdminJobSummaryDTO(
            id=row.id,
            task_type=row.task_type,
            status=row.status,
            target_type=row.target_type,
            target_id=row.target_id,
            attempt=row.attempt,
            max_attempts=row.max_attempts,
            error_code=row.error_code,
            error_summary=error_summary(row.error_code),
            queued_at=row.created_at,
            started_at=row.started_at,
            finished_at=row.finished_at,
        )
        for row in result.items
    ]
    return AdminJobPageDTO(items=items, page=page, size=size, total=result.total)
