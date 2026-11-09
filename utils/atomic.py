from typing import TypeVar

from core.exceptions import ServiceError
from pymongo import ReturnDocument

T = TypeVar("T")


async def atomic_status_transition(
    collection, request_id: int, from_status: str | list[str], to_status: str,
    extra_fields: dict | None = None, extra_filter: dict | None = None,
) -> dict | None:
    status_filter = {"$in": from_status} if isinstance(from_status, list) else from_status
    query = {"_id": request_id, "status": status_filter, **(extra_filter or {})}
    return await collection.find_one_and_update(
        query,
        {"$set": {"status": to_status, **(extra_fields or {})}},
        return_document=ReturnDocument.AFTER,
    )

async def atomic_transition(
    model: type[T],
    request_id: int,
    from_status: str | list[str],
    to_status: str,
    extra_fields: dict | None = None,
    extra_filter: dict | None = None,
    error_message: str | None = None,
) -> T:
    """Атомарный переход статуса с возвратом модели или ServiceError при гонке."""
    updated = await atomic_status_transition(
        model.get_pymongo_collection(), request_id, from_status, to_status,
        extra_fields=extra_fields, extra_filter=extra_filter,
    )
    if not updated:
        raise ServiceError(error_message or f"❌ Заявка #{request_id} уже обработана.")
    return model(**updated)