from typing import TypeVar

from sqlalchemy import update

from core.exceptions import ServiceError
from database.connection import Session

T = TypeVar("T")


async def atomic_status_transition(
    model,
    request_id: int,
    from_status: str | list[str],
    to_status: str,
    extra_fields: dict | None = None,
    extra_filter: dict | None = None,
) -> dict | None:
    from_list = from_status if isinstance(from_status, list) else [from_status]
    conditions = [model.id == request_id, model.status.in_(from_list)]
    conditions += [getattr(model, k) == v for k, v in (extra_filter or {}).items()]

    stmt = (
        update(model)
        .where(*conditions)
        .values(status=to_status, **(extra_fields or {}))
        .returning(model)
    )
    async with Session() as s:
        row = (await s.execute(stmt)).scalar_one_or_none()
        await s.commit()

    if row is None:
        return None
    return {attr.key: getattr(row, attr.key) for attr in model.__mapper__.column_attrs}


async def atomic_transition(
    model: type[T],
    request_id: int,
    from_status: str | list[str],
    to_status: str,
    extra_fields: dict | None = None,
    extra_filter: dict | None = None,
    error_message: str | None = None,
) -> T:
    updated = await atomic_status_transition(
        model,
        request_id,
        from_status,
        to_status,
        extra_fields=extra_fields,
        extra_filter=extra_filter,
    )
    if not updated:
        raise ServiceError(error_message or f"❌ Заявка #{request_id} уже обработана.")
    return model(**updated)