import logging

from beanie import init_beanie
from pymongo import AsyncMongoClient

from core import config
from database.counters import Counter
from database.models import (
    BottomMessage,
    DismissalRequest,
    Division,
    ReinstatementRequest,
    RoleRequest,
    SupplyRequest,
    TransferRequest,
    User,
    TimeoffRequest,
    SSOPatrolRequest,
    MaterialsReport,
    LogisticsRequest,
    LeaveRequest,
    PromotionRequest,
    CallsignRequest,
    Setting,
)

_IS_INITIALIZED = False
MODELS = [
    User,
    Division,
    ReinstatementRequest,
    BottomMessage,
    RoleRequest,
    SupplyRequest,
    DismissalRequest,
    TransferRequest,
    Counter,
    TimeoffRequest,
    SSOPatrolRequest,
    MaterialsReport,
    LogisticsRequest,
    LeaveRequest,
    PromotionRequest,
    CallsignRequest,
    Setting,
]


async def establish_db_connection():
    global _IS_INITIALIZED
    if _IS_INITIALIZED:
        return

    client = AsyncMongoClient(config.MONGO_URI, tz_aware=True)

    await init_beanie(
        database=client.get_database(config.MONGO_DB_NAME), document_models=MODELS
    )

    _IS_INITIALIZED = True
    logging.info("Database connection established")
