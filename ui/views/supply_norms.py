"""Панель настройки норм склада по подразделениям и званиям (/supply_norms)."""
import logging
from typing import Awaitable, Callable

import discord

from core.constants import RANKS
from core.exceptions import ServiceError
from database import divisions
from services import supply_norms
from ui.modals.supply_norms import SupplyNormLimitsModal, norms_guard

logger = logging.getLogger(__name__)

BLURPLE = discord.Color.blurple()
RED = discord.Color.red()


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _text(content: str) -> discord.ui.TextDisplay:
    return discord.ui.TextDisplay(content)


def _sep() -> discord.ui.Separator:
    return discord.ui.Separator(visible=True)


def _button(label: str, emoji: str | None, callback, style=discord.ButtonStyle.secondary,
            disabled: bool = False) -> discord.ui.Button:
    button = discord.ui.Button(label=label, emoji=emoji, style=style, disabled=disabled)
    button.callback = callback
    return button


def _row(*items) -> discord.ui.ActionRow:
    row = discord.ui.ActionRow()
    for item in items:
        row.add_item(item)
    return row


class SupplyNormsPanel(discord.ui.LayoutView):
    def __init__(self):
        super().__init__(timeout=600)
        self.division_id: int | None = None
        self.norm_key: int | None = None
        self.home()

    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        return await norms_guard(interaction)

    def _show(self, container: discord.ui.Container) -> None:
        self.clear_items()
        self.add_item(container)

    async def _push(self, interaction: discord.Interaction) -> None:
        if interaction.response.is_done():
            await interaction.edit_original_response(view=self)
        else:
            await interaction.response.edit_message(view=self)

    @staticmethod
    def _division_summary(division_id: int) -> str:
        if supply_norms.is_closed(division_id):
            return "🚫 склад не выдаётся"
        count = len(supply_norms.norms_for(division_id))
        return f"диапазонов званий: {count}" if count else "только общие лимиты"

    def home(self, status: str | None = None) -> None:
        self.division_id = self.norm_key = None
        container = discord.ui.Container(accent_color=BLURPLE)
        container.add_item(_text(
            "## 📦 Нормы склада\n"
            "-# На одну выдачу, по подразделениям и званиям. "
            f"Общие лимиты действуют всегда: {supply_norms.general_limits_text()}"
        ))
        if status:
            container.add_item(_text(_clip(status, 1000)))
        container.add_item(_sep())

        lines, options = [], []
        for division in sorted(divisions.divisions, key=lambda d: d.division_id):
            lines.append(f"**{division.abbreviation}** — {self._division_summary(division.division_id)}")
            options.append(discord.SelectOption(
                label=_clip(f"{division.abbreviation} — {division.name}", 100), value=str(division.division_id),
            ))
        container.add_item(_text("\n".join(lines) or "Подразделения не загружены."))

        if options:
            select = discord.ui.Select(placeholder="Выберите подразделение…", options=options[:25])

            async def on_pick(interaction: discord.Interaction):
                self.division_id = int(select.values[0])
                self.division_screen()
                await self._push(interaction)

            select.callback = on_pick
            container.add_item(_row(select))
        self._show(container)

    def division_screen(self, status: str | None = None) -> None:
        self.norm_key = None
        division = divisions.get_division(self.division_id)
        title = f"{division.abbreviation} · {division.name}" if division else f"Подразделение #{self.division_id}"
        closed = supply_norms.is_closed(self.division_id)
        norms = supply_norms.norms_for(self.division_id)

        container = discord.ui.Container(accent_color=RED if closed else BLURPLE)
        container.add_item(_text(f"## 📦 {_clip(title, 200)}"))
        if status:
            container.add_item(_text(_clip(status, 1000)))
        container.add_item(_sep())

        if closed:
            note = "\n-# Нормы ниже сохранены и заработают, если открыть склад." if norms else ""
            container.add_item(_text(f"🚫 **Склад подразделению не выдаётся.**{note}"))
        elif not norms:
            container.add_item(_text(
                "Норм нет — действуют только общие лимиты.\n-# Добавьте диапазон званий, чтобы задать норму."
            ))

        for norm in norms:
            section = discord.ui.Section(accessory=_button("Изменить", "✏️", self._open_norm(norm.min_rank)))
            section.add_item(_text(
                f"### {norm.rank_range}\n" + "\n".join(supply_norms.describe(norm, full_weapon_list=False))
            ))
            container.add_item(section)

        container.add_item(_sep())
        toggle = (
            _button("Открыть склад", "✅", self.on_toggle_closed, discord.ButtonStyle.success) if closed
            else _button("Закрыть склад", "🚫", self.on_toggle_closed, discord.ButtonStyle.danger)
        )
        container.add_item(_row(
            _button("Добавить диапазон", "➕", self.on_add_norm, discord.ButtonStyle.primary,
                    disabled=len(norms) >= supply_norms.MAX_NORMS_PER_DIVISION),
            toggle,
            _button("Назад", "⬅️", self.on_home),
        ))
        self._show(container)

    def norm_screen(self, status: str | None = None) -> None:
        norm = supply_norms.get_norm(self.division_id, self.norm_key) if self.norm_key is not None else None
        if norm is None:
            if self.norm_key is not None:
                status = "❌ Диапазон не найден — возможно, его уже изменили или удалили."
            self.division_screen(status)
            return

        container = discord.ui.Container(accent_color=BLURPLE)
        container.add_item(_text(
            f"## {supply_norms.division_label(self.division_id)} · {norm.rank_range}\n"
            "-# Норма на одну выдачу. Без лимита — действуют только общие лимиты."
        ))
        if status:
            container.add_item(_text(_clip(status, 1000)))
        container.add_item(_sep())
        container.add_item(_text(_clip("\n".join(supply_norms.describe(norm)), 1500)))
        container.add_item(_sep())

        container.add_item(_text("-# Звания (включительно)"))
        rank_from = discord.ui.Select(placeholder="Звание от…", options=[
            discord.SelectOption(label=RANKS[rank], value=str(rank), default=rank == norm.min_rank)
            for rank in supply_norms.NORM_RANKS
        ])
        rank_to = discord.ui.Select(placeholder="Звание до…", options=[
            discord.SelectOption(label=RANKS[rank], value=str(rank), default=rank == norm.max_rank)
            for rank in supply_norms.NORM_RANKS
        ])

        async def on_rank_from(interaction: discord.Interaction):
            new_min = int(rank_from.values[0])
            await self._apply_ranks(interaction, new_min, max(norm.max_rank, new_min))

        async def on_rank_to(interaction: discord.Interaction):
            new_max = int(rank_to.values[0])
            await self._apply_ranks(interaction, min(norm.min_rank, new_max), new_max)

        rank_from.callback = on_rank_from
        rank_to.callback = on_rank_to
        container.add_item(_row(rank_from))
        container.add_item(_row(rank_to))

        container.add_item(_text("-# Перечень оружия — если ничего не выбрано, разрешено любое"))
        weapons = discord.ui.Select(
            placeholder="Любое оружие",
            min_values=0,
            max_values=len(supply_norms.WEAPONS),
            options=[
                discord.SelectOption(
                    label=weapon, value=weapon,
                    default=norm.weapon_list is not None and weapon in norm.weapon_list,
                )
                for weapon in supply_norms.WEAPONS
            ],
        )

        async def on_weapons(interaction: discord.Interaction):
            weapon_list = list(weapons.values) or None
            await self._save(
                interaction,
                lambda: supply_norms.set_weapon_list(self.division_id, self.norm_key, weapon_list),
                "✅ Перечень оружия сохранён." if weapon_list else "✅ Разрешено любое оружие.",
                self.norm_screen,
            )

        weapons.callback = on_weapons
        container.add_item(_row(weapons))

        container.add_item(_sep())
        container.add_item(_row(
            _button("Количества", "✏️", self.on_limits_open, discord.ButtonStyle.primary),
            _button("Удалить диапазон", "🗑️", self.on_delete, discord.ButtonStyle.danger),
            _button("Назад", "⬅️", self.on_division_back),
        ))
        self._show(container)

    def delete_screen(self) -> None:
        norm = supply_norms.get_norm(self.division_id, self.norm_key) if self.norm_key is not None else None
        if norm is None:
            self.norm_screen()
            return

        container = discord.ui.Container(accent_color=RED)
        container.add_item(_text(
            f"## 🗑️ Удалить диапазон?\n-# {supply_norms.division_label(self.division_id)} · {norm.rank_range}"
        ))
        container.add_item(_sep())
        container.add_item(_text("Бойцы этих званий будут получать склад только по общим лимитам."))
        container.add_item(_row(
            _button("Да, удалить", "🗑️", self.on_delete_confirm, discord.ButtonStyle.danger),
            _button("Отмена", "✖️", self.on_delete_cancel),
        ))
        self._show(container)

    async def _save(self, interaction: discord.Interaction, action: Callable[[], Awaitable],
                    success: str, screen: Callable[[str], None]) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer()
        try:
            await action()
            status = success
            logger.info(f"Supply norms changed by {interaction.user} ({interaction.user.id}), "
                        f"division={self.division_id}: {success}")
        except ServiceError as error:
            status = error.message
        except Exception:
            logger.exception("Failed to update supply norms")
            status = "❌ Не удалось сохранить нормы, подробности в логах."
        screen(status)
        await self._push(interaction)

    async def _apply_ranks(self, interaction: discord.Interaction, min_rank: int, max_rank: int) -> None:
        key = self.norm_key

        async def action():
            await supply_norms.set_ranks(self.division_id, key, min_rank, max_rank)
            self.norm_key = min_rank

        span = RANKS[min_rank] if min_rank == max_rank else f"{RANKS[min_rank]} – {RANKS[max_rank]}"
        await self._save(interaction, action, f"✅ Звания: {span}.", self.norm_screen)

    async def apply_limits(self, interaction: discord.Interaction, limits: dict[str, int | None]) -> None:
        await self._save(
            interaction,
            lambda: supply_norms.set_limits(self.division_id, self.norm_key, limits),
            "✅ Количества сохранены.",
            self.norm_screen,
        )

    async def show_norm(self, interaction: discord.Interaction, status: str | None = None) -> None:
        self.norm_screen(status)
        await self._push(interaction)

    def _open_norm(self, min_rank: int):
        async def callback(interaction: discord.Interaction):
            self.norm_key = min_rank
            await self.show_norm(interaction)

        return callback

    async def on_home(self, interaction: discord.Interaction):
        self.home()
        await self._push(interaction)

    async def on_division_back(self, interaction: discord.Interaction):
        self.division_screen()
        await self._push(interaction)

    async def on_toggle_closed(self, interaction: discord.Interaction):
        close = not supply_norms.is_closed(self.division_id)
        await self._save(
            interaction,
            lambda: supply_norms.set_closed(self.division_id, close),
            "✅ Склад закрыт — заявки бойцов подразделения не принимаются." if close else "✅ Склад открыт.",
            self.division_screen,
        )

    async def on_add_norm(self, interaction: discord.Interaction):
        async def action():
            norm = await supply_norms.add_norm(self.division_id)
            self.norm_key = norm.min_rank

        await self._save(
            interaction, action, "✅ Диапазон добавлен — выберите звания и задайте количества.", self.norm_screen,
        )

    async def on_limits_open(self, interaction: discord.Interaction):
        norm = supply_norms.get_norm(self.division_id, self.norm_key) if self.norm_key is not None else None
        if norm is None:
            await self.show_norm(interaction)
            return
        await interaction.response.send_modal(SupplyNormLimitsModal(self, norm))

    async def on_delete(self, interaction: discord.Interaction):
        self.delete_screen()
        await self._push(interaction)

    async def on_delete_cancel(self, interaction: discord.Interaction):
        await self.show_norm(interaction)

    async def on_delete_confirm(self, interaction: discord.Interaction):
        key = self.norm_key
        await self._save(
            interaction,
            lambda: supply_norms.delete_norm(self.division_id, key),
            "✅ Диапазон удалён.",
            self.division_screen,
        )