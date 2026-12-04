import logging
import os

import discord
import sentry_sdk
from discord.ext import commands

from core.config import GUILD_ID, SENTRY_DSN
from database import divisions
from database.connection import establish_db_connection
from database.models import RoleRequest, TimeoffRequest, ReinstatementRequest
from error_handling import _custom_view_on_error, on_tree_error, on_command_error
from ui.views import load_buttons
from services.audit import audit_logger

logger = logging.getLogger(__name__)

sentry_sdk.init(
    dsn=SENTRY_DSN,
    traces_sample_rate=0,
    data_collection={
        "user_info": False,
        "stack_frame_variables": {"mode": "denylist"},
        "database_query_data": False,
        "gen_ai": {"inputs": False, "outputs": False},
        "http_bodies": [],
    },
)

discord.ui.View.on_error = _custom_view_on_error
discord.ui.LayoutView.on_error = _custom_view_on_error

async def run_migrations() -> None:
    """
    Миграция статусов заявок со старой схемы (Кутуз) на новую схему (Арбат).
    Переводит устаревшие булевы поля checked/approved в единое поле status.
    """
    logger.info("Запуск миграций базы данных...")

    # 1. Миграция ReinstatementRequest
    reinstatement_col = ReinstatementRequest.get_pymongo_collection()
    res_reinst = await reinstatement_col.update_many(
        {"status": {"$exists": False}},
        [
            {
                "$set": {
                    "status": {
                        "$cond": [
                            {"$eq": ["$checked", False]},
                            "PENDING",
                            {
                                "$cond": [
                                    {"$eq": ["$approved", True]},
                                    "APPROVED",
                                    "REJECTED",
                                ]
                            },
                        ]
                    }
                }
            }
        ],
    )
    if res_reinst.modified_count > 0:
        logger.info(f"Миграция ReinstatementRequest: обновлено {res_reinst.modified_count} записей.")

    # 2. Миграция RoleRequest и TimeoffRequest (если остались старые документы без status)
    for model in (RoleRequest, TimeoffRequest):
        col = model.get_pymongo_collection()
        res = await col.update_many(
            {"status": {"$exists": False}},
            [
                {
                    "$set": {
                        "status": {
                            "$cond": [
                                {"$eq": ["$checked", False]},
                                "PENDING",
                                {
                                    "$cond": [
                                        {"$eq": ["$approved", True]},
                                        "APPROVED",
                                        "REJECTED",
                                    ]
                                },
                            ]
                        }
                    }
                }
            ],
        )
        if res.modified_count > 0:
            logger.info(f"Миграция {model.__name__}: обновлено {res.modified_count} записей.")

    logger.info("Миграции базы данных успешно завершены.")

class Bot(commands.Bot):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    async def on_ready(self):
        print("done")
        logger.info(f"Logged in as {self.user} (ID: {self.user.id})")
        logger.info("------")
        await run_migrations()
        from cogs.leave import restore_leave_timers
        await restore_leave_timers(self)

    async def _load_cogs(self):
        for file in os.listdir("./cogs"):
            if file.endswith(".py"):
                await self.load_extension(f"cogs.{file[:-3]}")
                logger.info(f"Loaded cog {file[:-3]}")

    async def setup_hook(self):
        await establish_db_connection()
        await divisions.load()

        from core import config
        from database.models import Setting
        if setting := await Setting.find_one(Setting.key == "supply_info_link"):
            config.SUPPLY_INFO_LINK = setting.value

        audit_logger.set_bot(self)

        load_buttons(self)
        await self._load_cogs()

        self.tree.on_error = on_tree_error

        guild = discord.Object(id=GUILD_ID)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)
        logger.info(f"Slash commands synced to guild {GUILD_ID}")

    async def getch_user(self, discord_id: int):
        if user := self.get_user(discord_id):
            return user
        return await self.fetch_user(discord_id)

    async def getch_member(self, discord_id: int):
        guild = self.get_guild(GUILD_ID)
        if member := guild.get_member(discord_id):
            return member

        try:
            return await guild.fetch_member(discord_id)
        except discord.NotFound:
            return None

    async def on_command_error(self, ctx, error):
        await on_command_error(ctx, error)
