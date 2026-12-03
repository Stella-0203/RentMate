"""Read-only communication queries for downstream modules.

This module is deliberately limited to immutable version reads. It does not
append versions, enqueue extraction, or import extraction/M07 code.
"""

import uuid

from sqlalchemy.orm import Session

from app.modules.communication import repo
from app.modules.communication.schemas import CommunicationVersionView
from app.shared.errors import AppError

_MISSING = "资源不存在"


class CommunicationQuery:
    """Read model used by M07 extraction; ownership chain is enforced here."""

    @staticmethod
    def get_version(
        db: Session,
        user_id: uuid.UUID,
        version_id: uuid.UUID,
        *,
        record_id: uuid.UUID | None = None,
    ) -> CommunicationVersionView:
        """Return one immutable version owned by the user.

        A missing version, a version owned by another user, or a record_id
        mismatch all use the same 404 OVERREACH response.
        """

        found = repo.get_owned_version(
            db,
            version_id,
            user_id,
            record_id=record_id,
        )
        if found is None:
            raise AppError("OVERREACH", _MISSING)
        version, record = found
        return CommunicationVersionView(
            id=version.id,
            record_id=record.id,
            property_id=record.property_id,
            version_no=version.version_no,
            content=version.content,
            created_at=version.created_at,
        )


    @staticmethod
    def get_current_version(
        db: Session,
        user_id: uuid.UUID,
        record_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> CommunicationVersionView:
        """Return the record's current version, optionally locking the record.

        This is the read/lock boundary used by M07 for the current-round check.
        A missing/foreign record and a record whose current version row is
        missing both use the same 404 OVERREACH response.
        """

        getter = repo.get_owned_record_for_update if for_update else repo.get_owned_record
        record = getter(db, record_id, user_id)
        if record is None:
            raise AppError("OVERREACH", _MISSING)
        version = repo.current_version(db, record.id)
        if version is None or version.version_no != record.current_version_no:
            raise AppError("OVERREACH", _MISSING)
        return CommunicationVersionView(
            id=version.id,
            record_id=record.id,
            property_id=record.property_id,
            version_no=version.version_no,
            content=version.content,
            created_at=version.created_at,
        )
