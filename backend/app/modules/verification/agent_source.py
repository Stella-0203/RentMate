"""Production contract source for extract_contract_items.

Read-only: the source loads the M08 task snapshot and the material text through
public services, then closes its own session. It never writes M04/M07/M11.
"""

import logging
import uuid

from sqlalchemy.orm import Session, sessionmaker

from app.modules.agent.contract import (
    FORMAL_CONTRACT_DEFINITIONS,
    ContractTaskContext,
    ContractValueHint,
)
from app.modules.archive import service as archive_service
from app.modules.archive.context import TEXT_LIMIT, TRUNCATION_MARK
from app.modules.identity.models import User
from app.modules.identity.schemas import CurrentUser
from app.modules.verification import service
from app.modules.verification.constants import VERIFICATION_ITEM_CODES
from app.shared.errors import AppError

logger = logging.getLogger("rentmate.verification.agent_source")


class M08ContractSource:
    """Production source backed by M08 snapshots and M04 material text."""

    def __init__(self, factory: sessionmaker[Session]) -> None:
        self._factory = factory

    def load(
        self,
        user_id: uuid.UUID,
        task_id: uuid.UUID,
    ) -> ContractTaskContext | None:
        session = self._factory()
        try:
            user_row = session.get(User, user_id)
            if user_row is None:
                session.rollback()
                return None
            user = CurrentUser(
                id=user_row.id,
                email=user_row.email,
                display_name=user_row.display_name,
                role=user_row.role,
                created_at=user_row.created_at,
            )
            try:
                task = service.get_task(session, user, task_id)
                material = archive_service.get_owned_material(
                    session, user, task.material_id
                )
            except AppError:
                session.rollback()
                return None
            if task.status != "processing":
                session.rollback()
                return None
            if (
                material.deleted_at is not None
                or material.parsed_text is None
                or not material.parsed_text.strip()
            ):
                session.rollback()
                return None

            definitions = FORMAL_CONTRACT_DEFINITIONS
            if tuple(item.item_code for item in definitions) != VERIFICATION_ITEM_CODES:
                logger.error("contract definitions do not match M08 item codes")
                session.rollback()
                return None
            hints = tuple(
                ContractValueHint(item.item_code, item.archive_value)
                for item in task.items
                if item.archive_value is not None
            )
            text = _truncate(material.parsed_text)
            session.rollback()
            return ContractTaskContext(text, definitions, hints)
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


def _truncate(raw: str) -> str:
    total = len(raw)
    if total <= TEXT_LIMIT:
        return raw
    room = TEXT_LIMIT - len(TRUNCATION_MARK)
    return raw[:room] + TRUNCATION_MARK
