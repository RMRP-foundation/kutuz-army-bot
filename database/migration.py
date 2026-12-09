import asyncio
import datetime
import logging
from pathlib import Path

import discord
from bson import json_util
from pymongo import AsyncMongoClient
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

from core import config
from core.constants import RoleType
from database.connection import engine
from database.models import (
    Blacklist,
    BottomMessage,
    CallsignRequest,
    DismissalRequest,
    DismissalType,
    Division,
    ExtendedRoleData,
    LeaveRequest,
    LeaveType,
    LogisticsRequest,
    LogisticsType,
    MaterialsReport,
    Position,
    PromotionRequest,
    ReinstatementData,
    ReinstatementRequest,
    RoleData,
    RoleRequest,
    SSOPatrolRequest,
    Setting,
    SupplyRequest,
    TimeoffRequest,
    TransferRequest,
    User,
)
from database.status import RequestStatus

logger = logging.getLogger(__name__)

MIGRATION_FLAG_KEY = "mongo_migrated"
BATCH_SIZE = 500
BACKUP_PATH = Path(__file__).resolve().parent.parent / "mongo_backup.json"


def _tz(dt: datetime.datetime | None) -> datetime.datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=datetime.timezone.utc)


def _tz_or_now(dt: datetime.datetime | None) -> datetime.datetime:
    return _tz(dt) or discord.utils.utcnow()


def _resolve_legacy_status(doc: dict) -> str:
    """Поддерживает старые документы Кутуза (checked/approved) и современные (status)."""
    if doc.get("status"):
        return doc["status"]
    if doc.get("checked") is False:
        return RequestStatus.PENDING.value
    if doc.get("approved") is True:
        return RequestStatus.APPROVED.value
    return RequestStatus.REJECTED.value


def _write_backup(dump: dict[str, list[dict]]) -> None:
    payload = json_util.dumps(dump, ensure_ascii=False, indent=2)
    BACKUP_PATH.write_text(payload, encoding="utf-8")


async def _insert_batches(conn, model, rows: list[dict]) -> int:
    if not rows:
        return 0
    for i in range(0, len(rows), BATCH_SIZE):
        stmt = insert(model.__table__).values(rows[i : i + BATCH_SIZE]).on_conflict_do_nothing()
        await conn.execute(stmt)
    return len(rows)


async def migrate_from_mongo_if_needed() -> None:
    """Сохраняет mongo_backup.json и переносит базу в PostgreSQL."""
    if await Setting.find_one(Setting.key == MIGRATION_FLAG_KEY) is not None:
        return

    if not config.MONGO_URI:
        logger.info("MONGO_URI is not set; skipping MongoDB -> PostgreSQL migration.")
        return

    logger.info("Starting one-time migration from MongoDB (%s) to PostgreSQL...", config.MONGO_DB_NAME)
    mongo_client = AsyncMongoClient(config.MONGO_URI, tz_aware=True)

    try:
        db = mongo_client.get_database(config.MONGO_DB_NAME)
        collection_names = sorted(
            name for name in await db.list_collection_names()
            if not name.startswith("system.")
        )
        full_dump = {
            name: await db[name].find({}).to_list(length=None)
            for name in collection_names
        }
    finally:
        await mongo_client.close()

    await asyncio.to_thread(_write_backup, full_dump)
    logger.info("MongoDB backup saved to %s (%d collections)", BACKUP_PATH, len(full_dump))

    raw = lambda name: full_dump.get(name, [])

    counters: dict[str, int] = {
        doc["name"]: int(doc.get("value", 0))
        for doc in raw("counters")
        if "name" in doc
    }

    async with engine.begin() as conn:
        # 1. Divisions
        div_rows = [
            {
                "division_id": doc["id"] if "id" in doc else doc["division_id"],
                "name": doc["name"],
                "abbreviation": doc["abbreviation"],
                "role_id": doc["role_id"],
                "transfer_channel": doc.get("transfer_channel"),
                "description": doc.get("description"),
                "emoji": doc.get("emoji"),
                "positions": (
                    [Position.model_validate(p) for p in doc["positions"]]
                    if doc.get("positions")
                    else None
                ),
                "promotion_channel": doc.get("promotion_channel"),
            }
            for doc in raw("divisions")
        ]
        await _insert_batches(conn, Division, div_rows)

        # 2. Users
        user_rows = [
            {
                "discord_id": doc["discord_id"],
                "static": doc.get("static"),
                "first_name": doc.get("first_name"),
                "last_name": doc.get("last_name"),
                "rank": doc.get("rank"),
                "position": doc.get("position"),
                "division": doc.get("division"),
                "leave_status": doc.get("leave_status"),
                "invited_at": _tz(doc.get("invited_at")),
                "transferred_at": _tz(doc.get("transferred_at")),
                "blacklist": Blacklist.model_validate(doc["blacklist"]) if doc.get("blacklist") else None,
                "last_supply_at": _tz(doc.get("last_supply_at")),
                "pre_inited": bool(doc.get("pre_inited", False)),
            }
            for doc in raw("users")
        ]
        await _insert_batches(conn, User, user_rows)

        # 3. ReinstatementRequest
        reinst_rows = [
            {
                "id": doc["_id"],
                "user": doc["user"],
                "data": ReinstatementData.model_validate(doc["data"]),
                "status": _resolve_legacy_status(doc),
                "rank": doc.get("rank"),
                "reject_reason": doc.get("reject_reason"),
                "sent_at": _tz_or_now(doc.get("sent_at")),
            }
            for doc in raw("reinstatement_requests")
        ]
        await _insert_batches(conn, ReinstatementRequest, reinst_rows)

        # 4. RoleRequest
        role_rows = [
            {
                "id": doc["_id"],
                "user": doc["user"],
                "role_type": RoleType(doc.get("role_type") or RoleType.ARMY.value),
                "data": RoleData.model_validate(doc["data"]) if doc.get("data") else None,
                "extended_data": (
                    ExtendedRoleData.model_validate(doc["extended_data"])
                    if doc.get("extended_data")
                    else None
                ),
                "status": _resolve_legacy_status(doc),
                "reviewer_id": doc.get("reviewer_id"),
                "sent_at": _tz_or_now(doc.get("sent_at")),
                "message_id": doc.get("message_id"),
            }
            for doc in raw("role_requests")
        ]
        await _insert_batches(conn, RoleRequest, role_rows)

        # 5. TimeoffRequest
        timeoff_rows = [
            {
                "id": doc["_id"],
                "user_id": doc["user_id"],
                "data": RoleData.model_validate(doc["data"]),
                "status": _resolve_legacy_status(doc),
                "period": doc.get("period"),
                "sent_at": _tz_or_now(doc.get("sent_at")),
                "reviewed_at": _tz(doc.get("reviewed_at")),
            }
            for doc in raw("timeoff_requests")
        ]
        await _insert_batches(conn, TimeoffRequest, timeoff_rows)

        # 6. SupplyRequest
        supply_rows = [
            {
                "id": doc["_id"],
                "user_id": doc["user_id"],
                "items": doc.get("items") or {},
                "status": doc.get("status") or RequestStatus.PENDING.value,
                "reviewer_id": doc.get("reviewer_id"),
                "created_at": _tz_or_now(doc.get("created_at")),
                "reviewed_at": _tz(doc.get("reviewed_at")),
                "message_id": doc.get("message_id"),
            }
            for doc in raw("supply_requests")
        ]
        await _insert_batches(conn, SupplyRequest, supply_rows)

        # 7. DismissalRequest
        dismissal_rows = [
            {
                "id": doc["_id"],
                "user_id": doc["user_id"],
                "type": DismissalType(doc["type"]),
                "full_name": doc["full_name"],
                "static": doc.get("static"),
                "rank_index": doc.get("rank_index"),
                "division_id": doc.get("division_id"),
                "position": doc.get("position"),
                "reject_reason": doc.get("reject_reason"),
                "status": doc.get("status") or RequestStatus.PENDING.value,
                "reviewer_id": doc.get("reviewer_id"),
                "created_at": _tz_or_now(doc.get("created_at")),
                "reviewed_at": _tz(doc.get("reviewed_at")),
            }
            for doc in raw("dismissal_requests")
        ]
        await _insert_batches(conn, DismissalRequest, dismissal_rows)

        # 8. TransferRequest
        transfer_rows = [
            {
                "id": doc["_id"],
                "user_id": doc["user_id"],
                "full_name": doc["full_name"],
                "static": doc.get("static") or 0,
                "name_age": doc.get("name_age") or "",
                "timezone": doc.get("timezone") or "",
                "online_prime": doc.get("online_prime") or "",
                "motivation": doc.get("motivation") or "",
                "new_division_id": doc["new_division_id"],
                "old_division_id": doc.get("old_division_id") if doc.get("old_division_id") is not None else 0,
                "status": doc["status"],
                "old_reviewer_id": doc.get("old_reviewer_id"),
                "new_reviewer_id": doc.get("new_reviewer_id"),
                "created_at": _tz_or_now(doc.get("created_at")),
                "old_reviewed_at": _tz(doc.get("old_reviewed_at")),
                "new_reviewed_at": _tz(doc.get("new_reviewed_at")),
                "reject_reason": doc.get("reject_reason"),
            }
            for doc in raw("transfer_requests")
        ]
        await _insert_batches(conn, TransferRequest, transfer_rows)

        # 9. SSOPatrolRequest
        patrol_rows = [
            {
                "id": doc["_id"],
                "user_id": doc["user_id"],
                "full_name": doc["full_name"],
                "reason": doc["reason"],
                "date": _tz_or_now(doc.get("date")),
                "status": doc.get("status") or RequestStatus.PENDING.value,
                "reviewer_id": doc.get("reviewer_id"),
            }
            for doc in raw("sso_patrol_requests")
        ]
        await _insert_batches(conn, SSOPatrolRequest, patrol_rows)

        # 10. MaterialsReport
        materials_rows = [
            {
                "id": doc["_id"],
                "user_id": doc["user_id"],
                "full_name": doc["full_name"],
                "quantity": doc["quantity"],
                "evidence": doc["evidence"],
                "created_at": _tz_or_now(doc.get("created_at")),
            }
            for doc in raw("materials_reports")
        ]
        await _insert_batches(conn, MaterialsReport, materials_rows)

        # 11. LogisticsRequest
        logistics_rows = [
            {
                "id": doc["_id"],
                "user_id": doc["user_id"],
                "nickname": doc["nickname"],
                "faction": doc["faction"],
                "supply_type": LogisticsType(doc["supply_type"]),
                "status": doc.get("status") or RequestStatus.PENDING.value,
                "reviewer_name": doc.get("reviewer_name"),
                "message_id": doc.get("message_id"),
                "created_at": _tz_or_now(doc.get("created_at")),
            }
            for doc in raw("logistics_requests")
        ]
        await _insert_batches(conn, LogisticsRequest, logistics_rows)

        # 12. LeaveRequest
        leave_rows = [
            {
                "id": doc["_id"],
                "user_id": doc["user_id"],
                "leave_type": LeaveType(doc["leave_type"]),
                "reason": doc["reason"],
                "starts_at": _tz(doc.get("starts_at")),
                "ends_at": _tz(doc.get("ends_at")),
                "original_nick": doc.get("original_nick"),
                "status": doc.get("status") or RequestStatus.PENDING.value,
                "reviewer_id": doc.get("reviewer_id"),
                "annuller_id": doc.get("annuller_id"),
                "annulled_at": _tz(doc.get("annulled_at")),
                "created_at": _tz_or_now(doc.get("created_at")),
                "approved_at": _tz(doc.get("approved_at")),
                "message_id": doc.get("message_id"),
            }
            for doc in raw("leave_requests")
        ]
        await _insert_batches(conn, LeaveRequest, leave_rows)

        # 13. PromotionRequest
        promo_rows = [
            {
                "id": doc["_id"],
                "user_id": doc["user_id"],
                "division_id": doc["division_id"],
                "current_rank": doc["current_rank"],
                "target_rank": doc["target_rank"],
                "evidence": doc.get("evidence") or {},
                "score": doc.get("score"),
                "reject_reason": doc.get("reject_reason"),
                "status": doc.get("status") or RequestStatus.PENDING.value,
                "reviewer_id": doc.get("reviewer_id"),
                "promoted_by": doc.get("promoted_by"),
                "created_at": _tz_or_now(doc.get("created_at")),
                "message_id": doc.get("message_id"),
            }
            for doc in raw("promotion_reports")
        ]
        await _insert_batches(conn, PromotionRequest, promo_rows)

        # 14. CallsignRequest
        callsign_rows = [
            {
                "id": doc["_id"],
                "user_id": doc["user_id"],
                "full_name": doc["full_name"],
                "callsign": doc["callsign"],
                "status": doc.get("status") or RequestStatus.PENDING.value,
                "reviewer_id": doc.get("reviewer_id"),
                "created_at": _tz_or_now(doc.get("created_at")),
                "reviewed_at": _tz(doc.get("reviewed_at")),
            }
            for doc in raw("callsign_requests")
        ]
        await _insert_batches(conn, CallsignRequest, callsign_rows)

        # 15. Setting & BottomMessage
        setting_rows = [
            {"key": doc["key"], "value": doc["value"]}
            for doc in raw("settings")
        ]
        await _insert_batches(conn, Setting, setting_rows)

        bottom_rows = [
            {"channel_id": doc["channel_id"], "message_id": doc["message_id"]}
            for doc in raw("bottom_messages")
        ]
        await _insert_batches(conn, BottomMessage, bottom_rows)

        # 16. Синхронизация sequence
        id_tables = (
            "reinstatement_requests",
            "role_requests",
            "timeoff_requests",
            "supply_requests",
            "dismissal_requests",
            "transfer_requests",
            "sso_patrol_requests",
            "materials_reports",
            "logistics_requests",
            "leave_requests",
            "promotion_reports",
            "callsign_requests",
        )
        for table in id_tables:
            max_id = await conn.scalar(text(f"SELECT COALESCE(MAX(id), 0) FROM {table}"))
            seq_val = max(int(max_id or 0), counters.get(table, 0))
            if seq_val > 0:
                await conn.execute(
                    text("SELECT setval(pg_get_serial_sequence(:t, 'id'), :v, true)"),
                    {"t": table, "v": seq_val},
                )
            else:
                await conn.execute(
                    text("SELECT setval(pg_get_serial_sequence(:t, 'id'), 1, false)"),
                    {"t": table},
                )

        # 17. Маркер завершения миграции
        await conn.execute(
            insert(Setting.__table__)
            .values(key=MIGRATION_FLAG_KEY, value=discord.utils.utcnow().isoformat())
            .on_conflict_do_nothing()
        )

    logger.info(
        "MongoDB -> PostgreSQL migration completed: %d divisions, %d users.",
        len(div_rows),
        len(user_rows),
    )