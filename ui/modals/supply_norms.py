from typing import TYPE_CHECKING

import discord

from services.supply_norms import SupplyNorm
from utils.helpers import safe_respond
from utils.permissions import can_manage_supply_norms

if TYPE_CHECKING:
    from ui.views.supply_norms import SupplyNormsPanel

EMPTY_HINT = "Пусто — без лимита, 0 — не выдаётся"


async def norms_guard(interaction: discord.Interaction) -> bool:
    """Доступ к панели норм — сервисные аккаунты и Полковник+."""
    if await can_manage_supply_norms(interaction.user.id):
        return True
    await safe_respond(interaction, "⛔ Нет доступа")
    return False


def parse_limit(raw: str, name: str) -> int | None:
    value = raw.strip()
    if value in ("", "-"):
        return None
    if not (value.isascii() and value.isdigit()):
        raise ValueError(f"{name}: введите число или оставьте поле пустым.")
    return int(value)


def parse_armor(raw: str) -> tuple[int | None, int | None]:
    value = raw.strip()
    if value in ("", "-"):
        return None, None
    parts = value.split("/")
    if len(parts) == 1:
        limit = parse_limit(parts[0], "Бронежилеты")
        return limit, limit
    if len(parts) != 2:
        raise ValueError("Бронежилеты: формат «тяжёлые/средние», например 10/15.")
    return parse_limit(parts[0], "Тяжёлые бронежилеты"), parse_limit(parts[1], "Средние бронежилеты")


def _fmt(value: int | None) -> str:
    return "-" if value is None else str(value)


def _number_input(value: int | None) -> discord.ui.TextInput:
    return discord.ui.TextInput(default=None if value is None else str(value), required=False, max_length=4)


class SupplyNormLimitsModal(discord.ui.Modal):
    def __init__(self, panel: "SupplyNormsPanel", norm: SupplyNorm):
        super().__init__(title="Количества на одну выдачу")
        self.panel = panel

        self.weapons = _number_input(norm.weapons)
        self.armor = discord.ui.TextInput(
            default=f"{_fmt(norm.heavy_armor)}/{_fmt(norm.medium_armor)}" if norm.has_armor_limit else None,
            placeholder="тяжёлые/средние, например 10/15",
            required=False,
            max_length=11,
        )
        self.medkits = _number_input(norm.medkits)
        self.painkillers = _number_input(norm.painkillers)
        self.defibs = _number_input(norm.defibs)

        self.add_item(discord.ui.Label(text="Оружие, единиц всего", description=EMPTY_HINT, component=self.weapons))
        self.add_item(discord.ui.Label(
            text="Бронежилеты: тяжёлые / средние",
            description="Один тип за выдачу. «-» — без лимита для типа, 0 — не выдаётся",
            component=self.armor,
        ))
        self.add_item(discord.ui.Label(
            text="Аптечки (армейские + комплекты мед. пом.)", description=EMPTY_HINT, component=self.medkits,
        ))
        self.add_item(discord.ui.Label(text="Обезболивающее", description=EMPTY_HINT, component=self.painkillers))
        self.add_item(discord.ui.Label(text="Дефибрилляторы", description=EMPTY_HINT, component=self.defibs))

    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        return await norms_guard(interaction)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            heavy, medium = parse_armor(self.armor.value)
            limits = {
                "weapons": parse_limit(self.weapons.value, "Оружие"),
                "heavy_armor": heavy,
                "medium_armor": medium,
                "medkits": parse_limit(self.medkits.value, "Аптечки"),
                "painkillers": parse_limit(self.painkillers.value, "Обезболивающее"),
                "defibs": parse_limit(self.defibs.value, "Дефибрилляторы"),
            }
        except ValueError as error:
            await self.panel.show_norm(interaction, f"❌ {error}")
            return

        await self.panel.apply_limits(interaction, limits)