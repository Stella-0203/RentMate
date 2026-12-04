"""M12 admin HTTP routes. Every route is gated by the backend admin guard."""

from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.modules.admin import service
from app.modules.admin.schemas import AdminJobPageDTO, AdminOverviewDTO
from app.modules.identity.api import require_admin
from app.modules.identity.schemas import CurrentUser

router = APIRouter(prefix="/admin", tags=["admin"])

JobStatus = Literal[
    "queued",
    "running",
    "succeeded",
    "failed",
    "needs_manual",
    "cancelled",
]
JobTaskType = Literal[
    "extract_material",
    "extract_commitments",
    "organize_observation",
    "extract_contract_items",
    "summarize_comparison",
    "cleanup_material_file",
    "suggest_issues",
]


@router.get("/overview", response_model=AdminOverviewDTO)
async def overview(
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(require_admin),
) -> AdminOverviewDTO:
    return service.overview(db, actor)


@router.get("/jobs", response_model=AdminJobPageDTO)
async def list_jobs(
    status: JobStatus | None = Query(default=None),
    task_type: JobTaskType | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(require_admin),
) -> AdminJobPageDTO:
    return service.list_jobs(
        db,
        actor,
        status=status,
        task_type=task_type,
        page=page,
        size=size,
    )
