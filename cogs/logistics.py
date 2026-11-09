import asyncio
import datetime
import logging

import discord
from discord.ext import commands, tasks

from bot import Bot
from core import config
from database.models import LogisticsRequest
from database.status import RequestStatus
from ui.embeds.logistics import logistics_embed
from utils.helpers import safe_edit_message
from utils.atomic import atomic_status_transition

logger = logging.getLogger(__name__)

# 03:10 MSK = 00:10 UTC
RESTART_TIME = datetime.time(hour=0, minute=10, tzinfo=datetime.timezone.utc)
MSK = datetime.timezone(datetime.timedelta(hours=3))
EDIT_DELAY_SECONDS = 2.0


class Logistics(commands.Cog):
    def __init__(self, bot: Bot):
        self.bot = bot
        self.cleanup_task.start()

    async def cog_unload(self):
        self.cleanup_task.cancel()

    @tasks.loop(time=RESTART_TIME)
    async def cleanup_task(self):
        """Автоматически аннулирует PENDING-запросы на поставку за предыдущие сутки (по МСК)."""
        try:
            await self._expire_stale_requests()
        except Exception:
            logger.exception("Logistics cleanup task failed")

    @cleanup_task.before_loop
    async def _before_cleanup_task(self):
        await self.bot.wait_until_ready()

    async def _expire_stale_requests(self) -> None:
        now_msk = discord.utils.utcnow().astimezone(MSK)
        cutoff = now_msk.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(datetime.timezone.utc)

        pending = await LogisticsRequest.find(
            LogisticsRequest.status == RequestStatus.PENDING,
            LogisticsRequest.created_at < cutoff,
        ).sort("created_at").to_list()

        if not pending:
            return

        channel = self.bot.get_channel(config.CHANNELS["logistics"])
        collection = LogisticsRequest.get_pymongo_collection()

        for req in pending:
            updated_dict = await atomic_status_transition(
                collection,
                req.id,
                RequestStatus.PENDING,
                RequestStatus.EXPIRED,
            )
            if not updated_dict:
                continue

            if not channel or not req.message_id:
                continue

            expired_req = LogisticsRequest(**updated_dict)
            await safe_edit_message(
                channel.get_partial_message(req.message_id),
                embed=logistics_embed(expired_req),
                view=None,
            )
            await asyncio.sleep(EDIT_DELAY_SECONDS)


async def setup(bot: Bot):
    await bot.add_cog(Logistics(bot))