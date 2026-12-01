"""User and session lookups. Callers own the transaction."""

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.sql import func

from app.modules.identity.models import User, UserSession


def find_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(func.lower(User.email) == email.lower()))


def find_session_user(db: Session, token_hash: str) -> tuple[UserSession, User] | None:
    found = db.execute(
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(UserSession.refresh_token_hash == token_hash)
    ).one_or_none()
    if found is None:
        return None
    session_row, user = found
    return session_row, user
