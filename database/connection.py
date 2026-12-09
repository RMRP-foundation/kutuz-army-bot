import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from core.config import DATABASE_URL

engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

_IS_INITIALIZED = False


async def establish_db_connection():
    global _IS_INITIALIZED
    if _IS_INITIALIZED:
        return

    from database.base import Base
    import database.models  # noqa: F401
    from database.migration import migrate_from_mongo_if_needed

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Гарантируем, что колонка static может содержать NULL
        await conn.execute(text("ALTER TABLE dismissal_requests ALTER COLUMN static DROP NOT NULL;"))

    await migrate_from_mongo_if_needed()

    _IS_INITIALIZED = True
    logging.info("PostgreSQL database connection established")