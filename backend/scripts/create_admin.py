"""Controlled admin account bootstrap.

Creates an admin, or explicitly promotes an existing active user with
``--promote-existing``. Passwords are read from getpass or stdin, never from
argv, and are never printed. This script does not add HTTP role management,
an ops role, a table, or a migration.
"""

import argparse
import getpass
import re
import sys
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError

from app.core.settings import get_settings
from app.db.session import create_db_engine, create_session_factory
from app.modules.identity.models import User
from app.modules.identity.passwords import hash_password
from app.modules.identity.repo import find_user_by_email

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _validate_email(value: str) -> str:
    email = value.strip()
    if not email or len(email) > 320 or _EMAIL.fullmatch(email) is None:
        raise ValueError("invalid email")
    return email


def _validate_display_name(value: str) -> str:
    name = value.strip()
    if not 1 <= len(name) <= 40:
        raise ValueError("invalid display name")
    return name


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("Admin password: ")
        repeated = getpass.getpass("Repeat password: ")
        if password != repeated:
            raise ValueError("passwords do not match")
    if len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    return password


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create or promote a RentMate admin")
    parser.add_argument("--email", required=True)
    parser.add_argument("--display-name", required=True)
    parser.add_argument(
        "--promote-existing",
        action="store_true",
        help="Allow promoting an existing active user to admin",
    )
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the new-account password from one stdin line",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        email = _validate_email(args.email)
        display_name = _validate_display_name(args.display_name)
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2

    settings = get_settings()
    migration_url = settings.database_url_migrator
    if not migration_url:
        print(
            "refused: DATABASE_URL_MIGRATOR is required for admin bootstrap",
            file=sys.stderr,
        )
        return 2
    engine = create_db_engine(migration_url)
    factory = create_session_factory(engine)
    try:
        with factory() as db:
            existing = find_user_by_email(db, email)
            if existing is not None:
                if existing.role == "admin":
                    print("already_admin")
                    return 0
                if existing.status != "active":
                    print("refused: existing user is not active", file=sys.stderr)
                    return 2
                if not args.promote_existing:
                    print(
                        "refused: existing user; pass --promote-existing to promote",
                        file=sys.stderr,
                    )
                    return 2
                existing.role = "admin"
                existing.updated_at = datetime.now(timezone.utc)
                db.commit()
                print("promoted")
                return 0

            try:
                password = _read_password(args.password_stdin)
            except ValueError as exc:
                print(f"refused: {exc}", file=sys.stderr)
                return 2
            db.add(
                User(
                    email=email,
                    password_hash=hash_password(password),
                    display_name=display_name,
                    role="admin",
                    status="active",
                    session_version=0,
                )
            )
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                print("refused: email already exists", file=sys.stderr)
                return 2
            print("created")
            return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
