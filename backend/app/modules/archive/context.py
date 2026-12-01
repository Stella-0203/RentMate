"""Read-only context for extract_material. Callers own the transaction."""

import uuid

from sqlalchemy.orm import Session

from app.modules.archive.item_schemas import CatalogEntry, EffectiveValueView, ExtractContext
from app.modules.archive.items_service import effective_values
from app.modules.archive.models import Material
from app.modules.archive.repo import list_active_links
from app.modules.archive.service import get_owned_material
from app.modules.identity.schemas import CurrentUser

TEXT_LIMIT = 20_000
TRUNCATION_MARK = "[正文已截断]"
_PARSED = frozenset({"parsed", "extraction_failed"})


def build_context(db: Session, user: CurrentUser, material_id: uuid.UUID) -> ExtractContext:
    """archive.buildContext. Assemble extract input without writing or calling a model."""

    material = get_owned_material(db, user, material_id)
    property_ids = [
        link.target_id
        for link in list_active_links(db, material.id)
        if link.target_type == "property"
    ]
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
    if not raw:
        return None, False, False, 0, 0
    total = len(raw)
    if total <= TEXT_LIMIT:
        return raw, True, False, total, total
    room = TEXT_LIMIT - len(TRUNCATION_MARK)
    provided = raw[:room] + TRUNCATION_MARK
    return provided, True, True, total, len(provided)


def _catalog(values: list[EffectiveValueView]) -> list[CatalogEntry]:
    entries: list[CatalogEntry] = []
    seen: set[tuple[str | None, str, str, str, str]] = set()
    for view in values:
        key = (view.item_code, view.name, view.category, view.nature, view.value_type)
        if key in seen:
            continue
        seen.add(key)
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
