"""Layer-1 unit tests for property rules and schemas (no database).

Expectations from API_CONTRACT_V1 §2.3/§3.4, mock/fixtures/properties_list.json
and property_overview.json, and the M03 module spec. Ownership (404 OVERREACH)
is an HTTP/layer-3 concern and is intentionally not tested here.
"""

import pytest
from pydantic import ValidationError

from app.modules.property.schemas import (
    OverviewBadges,
    OverviewSections,
    PropertyCreate,
    PropertyStatus,
    PropertyUpdate,
)
from app.modules.property.service import DEFAULT_STATUS, enters_new_comparison


# --- creation shape (PROP-02, lightweight create) ---------------------------


def test_create_has_no_status_field_on_purpose() -> None:
    # Every property starts at to_learn (M03 spec §7); PROP-02 cannot set one.
    assert "status" not in PropertyCreate.model_fields


def test_default_status_is_to_learn() -> None:
    assert DEFAULT_STATUS is PropertyStatus.TO_LEARN


def test_create_requires_name_only() -> None:
    prop = PropertyCreate(name="徐汇两室")
    assert prop.source_channel is None
    assert prop.source_url is None
    assert prop.note is None


def test_create_rejects_empty_name() -> None:
    with pytest.raises(ValidationError):
        PropertyCreate(name="")


def test_create_rejects_overlong_name() -> None:
    # Phase-4 §3.3.1: name varchar(120); the contract gives no shorter bound.
    with pytest.raises(ValidationError):
        PropertyCreate(name="x" * 121)


# --- update shape (PROP-04, the only status entry) --------------------------


def test_update_cannot_reassign_plan() -> None:
    # A property never moves between plans; plan_id is absent from PATCH.
    assert "plan_id" not in PropertyUpdate.model_fields


def test_update_accepts_every_valid_status() -> None:
    # No transition restrictions: any state may move to any other (user-only).
    for status in PropertyStatus:
        update = PropertyUpdate(status=status)
        assert update.status is status


def test_update_rejects_unknown_status() -> None:
    # "非法状态值 422" (M03 spec §8).
    with pytest.raises(ValidationError):
        PropertyUpdate(status="rented")  # type: ignore[arg-type]


# --- comparison participation (01 doc §4.3) ---------------------------------


def test_abandoned_and_signed_are_excluded_from_new_comparisons() -> None:
    assert not enters_new_comparison(PropertyStatus.ABANDONED)
    assert not enters_new_comparison(PropertyStatus.SIGNED)
    assert enters_new_comparison(PropertyStatus.TO_LEARN)
    assert enters_new_comparison(PropertyStatus.CONSIDERING)


# --- overview shape (contract §3.4 + property_overview.json) -----------------


def test_overview_shape_matches_fixture_keys() -> None:
    # Locks the exact field sets against mock/fixtures/property_overview.json.
    sections = OverviewSections(pending=2, confirmed=3, recheck=1, excluded=1)
    badges = OverviewBadges(difference=1, recheck=1, source_unavailable=1)
    assert set(sections.model_dump()) == {"pending", "confirmed", "recheck", "excluded"}
    assert set(badges.model_dump()) == {"difference", "recheck", "source_unavailable"}
