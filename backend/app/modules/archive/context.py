"""Read-only context for extract_material. Callers own the transaction."""

import uuid

from sqlalchemy.orm import Session

from app.domain.constants import FORMAL_ITEM_CATALOG
from app.modules.archive.item_schemas import CatalogEntry, EffectiveValueView, ExtractContext
from app.modules.archive.items_service import effective_values
from app.modules.archive.models import Material
from app.modules.archive.repo import list_active_links
from app.modules.archive.service import get_owned_material
from app.modules.identity.schemas import CurrentUser
from app.shared.errors import AppError

TEXT_LIMIT = 20_000
TRUNCATION_MARK = "[正文已截断]"
_PARSED = frozenset({"parsed", "extraction_failed"})


def build_context(
    db: Session,
    user: CurrentUser,
    material_id: uuid.UUID,
    *,
    property_id: uuid.UUID | None = None,
) -> ExtractContext:
    """Assemble extract input without writing or calling a model.

    ``property_id`` selects one active property link for a multi-property
    material. Without it the caller retains the legacy all-active-links view;
    handlers then fail closed unless exactly one property exists.
    """

    material = get_owned_material(db, user, material_id)
    property_ids = [
        link.target_id
        for link in list_active_links(db, material.id)
        if link.target_type == "property"
    ]
    if property_id is not None:
        from app.modules.archive.service import _owned_property

        owned = _owned_property(db, user, property_id)
        if owned[1] != material.plan_id:
            raise AppError("OVERREACH", "资源不存在")
        if property_id not in property_ids:
            raise AppError(
                "VALIDATION_FAILED",
                "请求参数不正确",
                details=[{"field": "property_id", "issue": "not_linked"}],
            )
        property_ids = [property_id]
    values = effective_values(db, user, property_ids)
    text, present, truncated, total, provided = _body(material)
    return ExtractContext(
        material_id=material.id,
        material_type=material.material_type,
        title=material.title,
        mime_type=material.mime_type,
        origin=material.origin,
        property_ids=property_ids,
        text_present=present,
        truncated=truncated,
        total_characters=total,
        provided_characters=provided,
        text=text,
        catalog=_catalog(values),
        values=values,
    )


def _body(material: Material) -> tuple[str | None, bool, bool, int, int]:
    if material.deleted_at is not None or material.material_type == "image":
        return None, False, False, 0, 0
    if material.parse_status not in _PARSED:
        return None, False, False, 0, 0
    raw = material.parsed_text
    if not raw or not raw.strip():
        return None, False, False, 0, 0
    total = len(raw)
    if total <= TEXT_LIMIT:
        return raw, True, False, total, total
    room = TEXT_LIMIT - len(TRUNCATION_MARK)
    provided = raw[:room] + TRUNCATION_MARK
    return provided, True, True, total, len(provided)


def _catalog(values: list[EffectiveValueView]) -> list[CatalogEntry]:
    """Merge the formal catalog with the property's existing items.

    Formal metadata wins for a shared item_code. Existing custom codes are
    retained, and existing items without a code are retained as codeless
    entries. The values list is kept separate for the existing-value summary.
    """

    entries: list[CatalogEntry] = [
        CatalogEntry(
            item_code=item.item_code,
            name=item.name,
            category=item.category,
            nature=item.nature,
            value_type=item.value_type,
        )
        for item in FORMAL_ITEM_CATALOG
    ]
    seen_codes = {item.item_code for item in FORMAL_ITEM_CATALOG}
    seen_codeless: set[tuple[str, str, str, str]] = set()

    for view in values:
        if view.item_code is not None:
            if view.item_code in seen_codes:
                continue
            seen_codes.add(view.item_code)
        else:
            key = (view.name, view.category, view.nature, view.value_type)
            if key in seen_codeless:
                continue
            seen_codeless.add(key)

        entries.append(
            CatalogEntry(
                item_code=view.item_code,
                name=view.name,
                category=view.category,
                nature=view.nature,
                value_type=view.value_type,
            )
        )
    return entries
