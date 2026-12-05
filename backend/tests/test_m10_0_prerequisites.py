"""M10-0 prerequisite tests: catalog/defaults and M02/M03/M09 queries."""

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from sqlalchemy import text

from app.domain.comparison_defaults import DEFAULT_COMPARISON_DIMENSIONS
from app.domain.constants import FORMAL_ITEM_CATALOG
from app.modules.issue.models import Issue
from app.modules.issue.service import IssueQuery
from app.modules.planning.queries import PlanQuery
from app.modules.planning.schemas import PlanCreate
from app.modules.planning.service import create_plan
from app.modules.property.models import Property
from app.modules.property.queries import PropertyQuery
from app.modules.property.schemas import PropertyStatus
from app.shared.errors import AppError
from tests import _m02m03_support as support


@pytest.fixture(autouse=True)
def _cleanup():
    _purge_issues()
    support.purge()
    yield
    _purge_issues()
    support.purge()


def _purge_issues() -> None:
    with support.db_session() as db:
        db.execute(
            text(
                "DELETE FROM issues WHERE property_id IN ("
                "SELECT p.id FROM properties p JOIN rental_plans rp ON rp.id = p.plan_id "
                "WHERE rp.name LIKE 'm02m03-%')"
            )
        )
        db.commit()


def _plan(db, user, name: str = "m02m03-m10-0-plan"):
    support.provision_user(user)
    return create_plan(db, user.id, PlanCreate(name=name, city=None, area=None, note=None))


def _property(
    db,
    plan_id: uuid.UUID,
    name: str,
    status: str = "to_learn",
    created_at: datetime | None = None,
) -> Property:
    row = Property(plan_id=plan_id, name=name, status=status)
    if created_at is not None:
        row.created_at = created_at
    db.add(row)
    db.flush()
    return row


def _issue(db, property_id: uuid.UUID, user_id: uuid.UUID, status: str) -> Issue:
    now = datetime.now(timezone.utc)
    row = Issue(
        property_id=property_id,
        title=f"issue-{status}",
        origin="manual",
        status=status,
        created_by=user_id,
        resolved_at=now if status == "resolved" else None,
        closed_at=now if status == "closed_unresolved" else None,
    )
    db.add(row)
    db.flush()
    return row


def test_formal_catalog_v1_and_default_dimensions_are_frozen() -> None:
    assert [item.item_code for item in FORMAL_ITEM_CATALOG] == [
        "rent_monthly",
        "deposit_amount",
        "payment_terms",
    ]
    assert [item.name for item in FORMAL_ITEM_CATALOG] == ["月租金", "押金", "付款方式"]
    assert [
        (dimension.name, dimension.item_code)
        for dimension in DEFAULT_COMPARISON_DIMENSIONS
    ] == [
        ("租金", "rent_monthly"),
        ("押金", "deposit_amount"),
    ]


def test_plan_query_returns_summary_and_hides_foreign_plan() -> None:
    user = support.new_user()
    other = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        db.commit()

        summary = PlanQuery.owned_summary(db, plan.id, user.id)
        assert summary.id == plan.id
        assert summary.name == plan.name
        assert not isinstance(summary, type(plan))

        with pytest.raises(AppError) as caught:
            PlanQuery.owned_summary(db, plan.id, other.id)
        assert caught.value.code == "OVERREACH"


def test_property_query_returns_dtos_in_stable_order_and_hides_foreign_plan() -> None:
    user = support.new_user()
    other = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        created = datetime.now(timezone.utc)
        first = _property(db, plan.id, "first", "considering", created)
        second = _property(db, plan.id, "second", "abandoned", created + timedelta(seconds=1))
        db.commit()

        rows = PropertyQuery.list_for_plan(db, plan.id, user.id)
        assert [row.name for row in rows] == ["first", "second"]
        assert [row.id for row in rows] == [first.id, second.id]
        assert all(row.status in {PropertyStatus.CONSIDERING, PropertyStatus.ABANDONED} for row in rows)
        assert not any(isinstance(row, Property) for row in rows)

        with pytest.raises(AppError) as caught:
            PropertyQuery.list_for_plan(db, plan.id, other.id)
        assert caught.value.code == "OVERREACH"


def test_issue_query_open_count_counts_only_tracking() -> None:
    user = support.new_user()
    other = support.new_user()
    with support.db_session() as db:
        plan = _plan(db, user)
        property_row = _property(db, plan.id, "with-issues")
        _issue(db, property_row.id, user.id, "tracking")
        _issue(db, property_row.id, user.id, "tracking")
        _issue(db, property_row.id, user.id, "resolved")
        _issue(db, property_row.id, user.id, "closed_unresolved")
        db.commit()

        assert IssueQuery.open_count(db, property_row.id, user.id) == 2

        with pytest.raises(AppError) as caught:
            IssueQuery.open_count(db, property_row.id, other.id)
        assert caught.value.code == "OVERREACH"


def test_openapi_and_comparison_fixtures_match_frozen_contract() -> None:
    root = Path(__file__).resolve().parents[2]
    spec = yaml.safe_load((root / "API_OPENAPI_V1.yaml").read_text("utf-8"))
    schemas = spec["components"]["schemas"]
    cell_properties = schemas["ResultCell"]["properties"]
    assert "confirm_status" not in cell_properties
    row_properties = schemas["Result"]["properties"]["rows"]["items"]["properties"]
    assert "condition_label" in row_properties

    fixture = json.loads((root / "mock/fixtures/comparison_result.json").read_text("utf-8"))
    assert fixture["rows"]
    for row in fixture["rows"]:
        assert "condition_label" in row
        for cell in row["cells"]:
            assert "confirm_status" not in cell
    assert [
        row["dimension"]["item_code"] for row in fixture["rows"]
    ] == ["rent_monthly", "deposit_amount", "other_fees"]

    conditions = json.loads(
        (root / "mock/fixtures/comparison_result_conditions.json").read_text("utf-8")
    )
    labels = [row["condition_label"] for row in conditions["rows"]]
    assert labels == ["含物业费", "不含物业费"]
    assert all("confirm_status" not in cell for row in conditions["rows"] for cell in row["cells"])
