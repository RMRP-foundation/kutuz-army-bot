import discord
from discord import app_commands
from discord.ext import commands

from bot import Bot
from core.constants import RANKS, RankIndex
from ui.views.supply_norms import SupplyNormsPanel
from utils.helpers import safe_respond
from utils.permissions import can_manage_supply_norms


class SupplyNorms(commands.Cog):
    def __init__(self, bot: Bot):
        self.bot = bot

    @app_commands.command(name="supply_norms", description="Нормы выдачи склада по подразделениям и званиям")
    @app_commands.guild_only()
    async def supply_norms(self, interaction: discord.Interaction):
        if not await can_manage_supply_norms(interaction.user.id):
            await safe_respond(interaction, f"⛔ Доступно со звания {RANKS[RankIndex.COLONEL]}.")
            return
        await interaction.response.send_message(view=SupplyNormsPanel(), ephemeral=True)


async def setup(bot: Bot):
    await bot.add_cog(SupplyNorms(bot))