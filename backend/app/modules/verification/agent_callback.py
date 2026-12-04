"""Production M08 callback for extract_contract_items.

The callback runs inside M11's callback transaction. It validates the Job
target and maps the checked ten-item output into M08 Service findings; it never
commits and never writes M04/M07/M11 tables directly.
"""

import uuid

from sqlalchemy.orm import Session

from app.modules.agent.contract import ContractItems
from app.modules.agent.jobs import ClaimedJob, load_job_payload
from app.modules.identity.models import User
from app.modules.identity.schemas import CurrentUser
from app.modules.verification import service
from app.modules.verification.schemas import VerificationFinding
from app.shared.errors import AppError

_TARGET_INVALID = "target invalid"


def persist_contract_items(db: Session, job: ClaimedJob, output: object) -> None:
    """Apply one checked ContractItems result through M08 Service."""

    if not isinstance(output, ContractItems):
        raise RuntimeError("contract callback expected ContractItems")
    if job.task_type != "extract_contract_items" or job.target_type != "verification_task":
        raise RuntimeError(_TARGET_INVALID)
    payload = load_job_payload(db, job.id)
    raw_task_id = payload.get("verification_task_id")
    if raw_task_id is not None:
        if not isinstance(raw_task_id, str):
            raise RuntimeError(_TARGET_INVALID)
        try:
            if uuid.UUID(raw_task_id) != job.target_id:
                raise RuntimeError(_TARGET_INVALID)
        except ValueError as exc:
            raise RuntimeError(_TARGET_INVALID) from exc

    user_row = db.get(User, job.user_id)
    if user_row is None:
        raise AppError("OVERREACH", "资源不存在")
    user = CurrentUser(
        id=user_row.id,
        email=user_row.email,
        display_name=user_row.display_name,
        role=user_row.role,
        created_at=user_row.created_at,
    )
    findings = [
        VerificationFinding(
            item_code=item.item_code,
            found=item.found,
            excerpt=item.excerpt,
            locator=(
                None
                if item.locator is None
                else item.locator.model_dump(mode="json")
            ),
        )
        for item in output.items
    ]
    service.persist_agent_findings(db, user, job.target_id, findings)
