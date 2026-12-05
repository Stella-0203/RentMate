"""Read-only effective values and extract context."""

import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.agent.models import AgentJob
from app.modules.archive.context import TEXT_LIMIT, TRUNCATION_MARK, build_context
from app.modules.archive.item_models import DifferenceRecord, InformationHistory, InformationItem, SourceAssertion
from app.modules.archive.item_schemas import CatalogEntry
from app.modules.archive.items_service import effective_values
from app.modules.archive.models import Material, MaterialLink
from app.shared.errors import AppError
from tests.test_information_items import _actor, _api, _baseline, _open, _register, _seed, _stored_item


def test_effective_values_keep_status_and_source_flags(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, _plan_id, property_id = _seed(client)
        other_id = _register(client)
        with _open(client.app) as session:
            ready = _stored_item(session, property_id, name="可直接用", value_text="4500")
            _baseline(session, user_id, ready, "4500")
            disputed = _stored_item(session, property_id, name="有差异", value_text="4800")
            disputed_source = _baseline(session, user_id, disputed, "4800")
            session.add(DifferenceRecord(item_id=disputed.id, status="open"))
            pending = _stored_item(session, property_id, name="待确认", value_text="待核")
            reviewing = _stored_item(session, property_id, name="待复核", value_text="5000")
            _baseline(session, user_id, reviewing, "5000")
            reviewing.confirm_status = "recheck"
            hidden = _stored_item(
                session,
                property_id,
                name="已排除",
                confirm_status="excluded",
                status_before_exclusion="pending",
            )
            deleted_only = _stored_item(session, property_id, name="来源已删", value_text="1")
            deleted_source = _baseline(session, user_id, deleted_only, "1")
            deleted_source.source_status = "deleted"
            deleted_source.excerpt = None
            mixed = _stored_item(session, property_id, name="仍有来源", value_text="2")
            gone = _baseline(session, user_id, mixed, "2")
            gone.source_status = "deleted"
            gone.excerpt = None
            _source(session, user_id, mixed, "手工仍在")
            hidden_id = hidden.id
            versions = _versions(session, property_id)
            before = _counts(session, property_id)
            session.commit()
            views = effective_values(session, _actor(user_id), [property_id, property_id])
            again = _counts(session, property_id)
            assert _versions(session, property_id) == versions
        by_name = {row.name: row for row in views}
        assert set(by_name) == {"可直接用", "有差异", "待确认", "待复核", "来源已删", "仍有来源"}
        assert hidden_id not in {row.id for row in views}
        assert by_name["可直接用"].effective is True
        assert by_name["可直接用"].has_open_difference is False
        assert by_name["可直接用"].has_baseline is True
        assert by_name["可直接用"].has_available_source is True
        assert by_name["可直接用"].value_type == "text"
        assert by_name["可直接用"].value_text == "4500"
        assert by_name["有差异"].effective is False
        assert by_name["有差异"].has_open_difference is True
        assert by_name["有差异"].confirm_status == "confirmed"
        assert by_name["待确认"].effective is False
        assert by_name["待确认"].confirm_status == "pending"
        assert by_name["待确认"].has_baseline is False
        assert by_name["待复核"].effective is False
        assert by_name["待复核"].confirm_status == "recheck"
        assert by_name["待复核"].has_baseline is True
        assert by_name["来源已删"].has_available_source is False
        assert by_name["来源已删"].has_baseline is True
        assert by_name["仍有来源"].has_available_source is True
        assert again == before
        with _open(client.app) as session:
            with pytest.raises(AppError) as caught:
                effective_values(session, _actor(other_id), [property_id])
            assert caught.value.code == "OVERREACH"
        with _open(client.app) as session:
            with pytest.raises(AppError) as missing:
                effective_values(session, _actor(user_id), [uuid.uuid4()])
            assert missing.value.code == "OVERREACH"


def test_build_context_reads_parsed_text_and_reuses_effective_values(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, plan_id, property_id = _seed(client)
        other_id = _register(client)
        with _open(client.app) as session:
            item = _stored_item(session, property_id, name="租金", value_text="4500")
            item.item_code = "rent_amount"
            _baseline(session, user_id, item, "4500")
            excluded = _stored_item(
                session,
                property_id,
                name="排除项",
                confirm_status="excluded",
                status_before_exclusion="pending",
            )
            short = _material(session, plan_id, user_id, property_id, "brief.txt", "text", "parsed", "租金 4500")
            exact = _material(
                session,
                plan_id,
                user_id,
                property_id,
                "exact.txt",
                "text",
                "parsed",
                "甲" * TEXT_LIMIT,
            )
            long = _material(
                session,
                plan_id,
                user_id,
                property_id,
                "long.txt",
                "text",
                "parsed",
                "乙" * (TEXT_LIMIT + 1),
            )
            image = _material(
                session,
                plan_id,
                user_id,
                property_id,
                "photo.jpg",
                "image",
                "pending",
                "不应被当作正文",
                content_text="图片说明",
            )
            waiting = _material(
                session,
                plan_id,
                user_id,
                property_id,
                "wait.pdf",
                "pdf",
                "pending",
                "未完成",
                content_text="未解析",
            )
            failed = _material(
                session,
                plan_id,
                user_id,
                property_id,
                "bad.docx",
                "word",
                "parse_failed",
                "解析失败残留",
                content_text="失败原文",
            )
            removed = _material(
                session,
                plan_id,
                user_id,
                property_id,
                "gone.txt",
                "text",
                "parsed",
                None,
                deleted=True,
            )
            before = _counts(session, property_id)
            versions = _versions(session, property_id)
            statuses = _material_status(session, plan_id)
            session.commit()

            ready = build_context(session, _actor(user_id), short.id)
            same = effective_values(session, _actor(user_id), [property_id])
            exact_view = build_context(session, _actor(user_id), exact.id)
            long_view = build_context(session, _actor(user_id), long.id)
            image_view = build_context(session, _actor(user_id), image.id)
            waiting_view = build_context(session, _actor(user_id), waiting.id)
            failed_view = build_context(session, _actor(user_id), failed.id)
            removed_view = build_context(session, _actor(user_id), removed.id)
            after = _counts(session, property_id)

        assert ready.text == "租金 4500"
        assert ready.text_present is True
        assert ready.truncated is False
        assert ready.total_characters == len("租金 4500")
        assert ready.provided_characters == ready.total_characters
        assert ready.material_type == "text"
        assert ready.property_ids == [property_id]
        assert [row.name for row in ready.values] == [row.name for row in same]
        assert [row.effective for row in ready.values] == [row.effective for row in same]
        assert ready.catalog == [
            CatalogEntry(
                item_code="rent_monthly",
                name="月租金",
                category="cost",
                nature="fact",
                value_type="number",
            ),
            CatalogEntry(
                item_code="deposit_amount",
                name="押金",
                category="cost",
                nature="fact",
                value_type="number",
            ),
            CatalogEntry(
                item_code="payment_terms",
                name="付款方式",
                category="cost",
                nature="fact",
                value_type="text",
            ),
            CatalogEntry(
                item_code="rent_amount",
                name="租金",
                category="费用",
                nature="费用信息",
                value_type="text",
            ),
        ]
        assert excluded.name not in {row.name for row in ready.values}
        assert exact_view.truncated is False
        assert exact_view.provided_characters == TEXT_LIMIT
        assert exact_view.text == "甲" * TEXT_LIMIT
        assert long_view.truncated is True
        assert long_view.total_characters == TEXT_LIMIT + 1
        assert long_view.provided_characters == TEXT_LIMIT
        assert long_view.text is not None
        assert long_view.text.endswith(TRUNCATION_MARK)
        assert len(long_view.text) == TEXT_LIMIT
        for empty in (image_view, waiting_view, failed_view, removed_view):
            assert empty.text is None
            assert empty.text_present is False
            assert empty.truncated is False
            assert empty.total_characters == 0
            assert empty.provided_characters == 0
        assert image_view.material_type == "image"
        assert after == before
        with _open(client.app) as session:
            assert _versions(session, property_id) == versions
            assert _material_status(session, plan_id) == statuses
            with pytest.raises(AppError) as caught:
                build_context(session, _actor(other_id), short.id)
            assert caught.value.code == "OVERREACH"


def test_formal_catalog_is_available_for_empty_property(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, plan_id, property_id = _seed(client)
        with _open(client.app) as session:
            material = _material(
                session,
                plan_id,
                user_id,
                property_id,
                "empty.txt",
                "text",
                "parsed",
                "房源位于徐汇区，月租金4500元，押一付三。",
            )
            session.commit()
            context = build_context(session, _actor(user_id), material.id)

    assert context.values == []
    assert [entry.item_code for entry in context.catalog] == [
        "rent_monthly",
        "deposit_amount",
        "payment_terms",
    ]
    assert [entry.name for entry in context.catalog] == ["月租金", "押金", "付款方式"]


def test_formal_catalog_deduplicates_existing_code_and_keeps_custom_items(tmp_path: Path) -> None:
    with _api(tmp_path) as client:
        user_id, plan_id, property_id = _seed(client)
        with _open(client.app) as session:
            same_code = _stored_item(
                session,
                property_id,
                name="自定义月租",
                value_text="5000",
            )
            same_code.item_code = "rent_monthly"
            custom = _stored_item(session, property_id, name="楼层", value_text="8")
            custom.item_code = "custom_floor"
            codeless = _stored_item(session, property_id, name="备注", value_text="南向")
            material = _material(
                session,
                plan_id,
                user_id,
                property_id,
                "items.txt",
                "text",
                "parsed",
                "月租金5000元，楼层8层，南向。",
            )
            session.commit()
            context = build_context(session, _actor(user_id), material.id)

    codes = [entry.item_code for entry in context.catalog]
    assert codes.count("rent_monthly") == 1
    assert codes.count("payment_terms") == 1
    assert codes.count("custom_floor") == 1
    assert None in codes
    rent = next(entry for entry in context.catalog if entry.item_code == "rent_monthly")
    assert rent.name == "月租金"
    assert rent.value_type == "number"
    assert len(context.values) == 3


def _source(session: Session, user_id: uuid.UUID, item: InformationItem, excerpt: str) -> None:
    now = datetime.now(timezone.utc)
    session.add(
        SourceAssertion(
            item_id=item.id,
            source_type="manual",
            excerpt=excerpt,
            content_text=excerpt,
            source_status="available",
            asserted_at=now,
            asserted_by=user_id,
            created_at=now,
        )
    )
    session.flush()


def _material(
    session: Session,
    plan_id: uuid.UUID,
    user_id: uuid.UUID,
    property_id: uuid.UUID,
    title: str,
    material_type: str,
    parse_status: str,
    parsed_text: str | None,
    *,
    content_text: str | None = "占位",
    deleted: bool = False,
) -> Material:
    now = datetime.now(timezone.utc)
    row = Material(
        plan_id=plan_id,
        title=title,
        material_type=material_type,
        origin="upload",
        content_text=None if deleted else content_text,
        parsed_text=None if deleted else parsed_text,
        mime_type="text/plain",
        byte_size=1,
        parse_status=parse_status,
        uploaded_by=user_id,
        deleted_at=now if deleted else None,
        content_deleted_at=now if deleted else None,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    session.flush()
    session.add(
        MaterialLink(
            material_id=row.id,
            target_type="property",
            target_id=property_id,
            linked_by=user_id,
            linked_at=now,
        )
    )
    session.flush()
    return row


def _versions(session: Session, property_id: uuid.UUID) -> dict[uuid.UUID, int]:
    rows = session.scalars(select(InformationItem).where(InformationItem.property_id == property_id)).all()
    return {row.id: row.version for row in rows}


def _counts(session: Session, property_id: uuid.UUID) -> tuple[int, int, int, int, int]:
    items = select(InformationItem.id).where(InformationItem.property_id == property_id)
    history = session.scalar(
        select(func.count()).select_from(InformationHistory).where(InformationHistory.item_id.in_(items))
    )
    differences = session.scalar(
        select(func.count()).select_from(DifferenceRecord).where(DifferenceRecord.item_id.in_(items))
    )
    assertions = session.scalar(
        select(func.count()).select_from(SourceAssertion).where(SourceAssertion.item_id.in_(items))
    )
    jobs = session.scalar(select(func.count()).select_from(AgentJob))
    item_count = session.scalar(
        select(func.count()).select_from(InformationItem).where(InformationItem.property_id == property_id)
    )
    return int(item_count or 0), int(history or 0), int(differences or 0), int(assertions or 0), int(jobs or 0)


def _material_status(session: Session, plan_id: uuid.UUID) -> dict[uuid.UUID, str]:
    rows = session.scalars(select(Material).where(Material.plan_id == plan_id)).all()
    return {row.id: row.parse_status for row in rows}
