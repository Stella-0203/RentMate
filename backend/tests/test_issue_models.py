"""M09 ORM metadata checks. No database connection is required."""

from sqlalchemy import BigInteger, CheckConstraint, Text, UniqueConstraint

from app.db.base import Base
from app.db.models import import_all_models
from app.modules.issue.models import Issue, IssueLink, IssueLog

import_all_models()


def _fk(table, column: str):
    fk = next(iter(table.c[column].foreign_keys))
    return fk.column.table.name, fk.ondelete


def _check_text(table) -> str:
    return " ".join(
        str(constraint.sqltext)
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    )


def test_issue_tables_are_registered() -> None:
    assert {"issues", "issue_links", "issue_logs"} <= set(Base.metadata.tables)


def test_issue_columns_and_defaults() -> None:
    table = Issue.__table__
    assert [column.name for column in table.columns] == [
        "id",
        "property_id",
        "title",
        "description",
        "status",
        "origin",
        "created_by",
        "resolved_at",
        "closed_at",
        "created_at",
        "updated_at",
    ]
    assert table.c.id.primary_key
    assert _fk(table, "property_id") == ("properties", "RESTRICT")
    assert _fk(table, "created_by") == ("users", "RESTRICT")
    assert not table.c.title.nullable and table.c.title.type.length == 200
    assert not table.c.status.nullable and table.c.status.type.length == 24
    assert str(table.c.status.server_default.arg) == "'tracking'"
    assert not table.c.origin.nullable and table.c.origin.type.length == 24
    assert table.c.origin.server_default is None
    assert table.c.resolved_at.nullable and table.c.resolved_at.type.timezone is True
    assert table.c.closed_at.nullable and table.c.closed_at.type.timezone is True
    assert "priority" not in table.c


def test_issue_checks_and_indexes() -> None:
    table = Issue.__table__
    checks = _check_text(table)
    assert "tracking" in checks and "resolved" in checks and "closed_unresolved" in checks
    assert "manual" in checks and "viewing" in checks
    assert "verification" in checks and "claim" in checks
    assert "resolved_at" in checks and "closed_at" in checks
    assert {index.name for index in table.indexes} == {
        "ix_issues_property_id_status",
        "ix_issues_property_id_created_at",
    }


def test_issue_link_columns_and_constraints() -> None:
    table = IssueLink.__table__
    assert [column.name for column in table.columns] == [
        "id",
        "issue_id",
        "target_type",
        "target_id",
        "linked_at",
    ]
    assert isinstance(table.c.id.type, BigInteger)
    assert table.c.id.identity is not None
    assert _fk(table, "issue_id") == ("issues", "CASCADE")
    assert table.c.target_type.type.length == 24
    assert table.c.target_id.type.__class__.__name__ == "UUID"
    assert not table.c.target_id.foreign_keys
    unique = next(
        constraint
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    )
    assert [column.name for column in unique.columns] == [
        "issue_id",
        "target_type",
        "target_id",
    ]
    assert {index.name for index in table.indexes} == {
        "ix_issue_links_target_type_target_id",
    }


def test_issue_log_is_bigserial_and_append_only_metadata() -> None:
    table = IssueLog.__table__
    assert [column.name for column in table.columns] == [
        "id",
        "issue_id",
        "content",
        "actor_user_id",
        "created_at",
    ]
    assert isinstance(table.c.id.type, BigInteger)
    assert table.c.id.identity is not None
    assert _fk(table, "issue_id") == ("issues", "CASCADE")
    assert isinstance(table.c.content.type, Text)
    assert table.c.actor_user_id.nullable
    assert _fk(table, "actor_user_id") == ("users", "SET NULL")
    assert "updated_at" not in table.c
    assert {index.name for index in table.indexes} == {
        "ix_issue_logs_issue_id_created_at",
    }
