"""Нормы выдачи склада по подразделениям и званиям."""
import asyncio
import logging
from typing import Callable, TypeVar

from pydantic import BaseModel, Field

from core.constants import DivisionId, RANKS, RankIndex, SUPPLY_ITEMS, SUPPLY_LIMITS
from core.exceptions import ServiceError

logger = logging.getLogger(__name__)

T = TypeVar("T")

SETTING_KEY = "supply_norms"

HEAVY_ARMOR = "Тяжелый бронежилет"
MEDIUM_ARMOR = "Средний бронежилет"
ARMY_MEDKIT = "Армейская аптечка"
FIRST_AID_KIT = "Комплект мед. помощи"
PAINKILLER = "Обезболивающее"
DEFIBRILLATOR = "Дефибриллятор"
MEDKITS = (ARMY_MEDKIT, FIRST_AID_KIT)

WEAPONS = SUPPLY_ITEMS["Оружие"]

MIN_NORM_RANK = RankIndex.SENIOR_SERGEANT  # склад выдаётся со Старшего сержанта
NORM_RANKS = range(MIN_NORM_RANK, len(RANKS))
MAX_NORMS_PER_DIVISION = 8

LIMIT_FIELDS: dict[str, tuple[str, int]] = {
    "weapons": ("Оружие", SUPPLY_LIMITS["Оружие"]),
    "heavy_armor": ("Тяжёлые бронежилеты", SUPPLY_LIMITS["Броня"]),
    "medium_armor": ("Средние бронежилеты", SUPPLY_LIMITS["Броня"]),
    "medkits": ("Аптечки", SUPPLY_LIMITS["Медикаменты"]),
    "painkillers": ("Обезболивающее", SUPPLY_LIMITS["Обезболивающее"]),
    "defibs": ("Дефибрилляторы", SUPPLY_LIMITS["Дефибриллятор"]),
}


class SupplyNorm(BaseModel):
    """Норма на одну выдачу для диапазона званий. None — без лимита (действуют только общие)."""
    min_rank: int
    max_rank: int
    weapons: int | None = None
    weapon_list: list[str] | None = None
    heavy_armor: int | None = None
    medium_armor: int | None = None
    medkits: int | None = None
    painkillers: int | None = None
    defibs: int | None = None

    @property
    def rank_range(self) -> str:
        if self.min_rank == self.max_rank:
            return RANKS[self.min_rank]
        return f"{RANKS[self.min_rank]} – {RANKS[self.max_rank]}"

    @property
    def has_armor_limit(self) -> bool:
        return self.heavy_armor is not None or self.medium_armor is not None

    def covers(self, rank: int) -> bool:
        return self.min_rank <= rank <= self.max_rank

    def overlaps(self, min_rank: int, max_rank: int) -> bool:
        return self.min_rank <= max_rank and min_rank <= self.max_rank


class SupplyNormsConfig(BaseModel):
    closed_divisions: list[int] = Field(default_factory=list)
    norms: dict[int, list[SupplyNorm]] = Field(default_factory=dict)


def default_config() -> SupplyNormsConfig:
    """Стартовое состояние: норм нет, склад закрыт для ВБП, УР и ВА."""
    return SupplyNormsConfig(
        closed_divisions=[int(DivisionId.VBP), int(DivisionId.UR), int(DivisionId.VA)]
    )


_config: SupplyNormsConfig = default_config()
_lock = asyncio.Lock()


async def load() -> None:
    """Загружает нормы из БД; при первом запуске сохраняет нормы по умолчанию."""
    global _config
    from database.models import Setting

    setting = await Setting.find_one(Setting.key == SETTING_KEY)
    if setting is None:
        _config = default_config()
        await _persist(_config)
        logger.info("Supply norms initialized with defaults")
        return

    try:
        _config = SupplyNormsConfig.model_validate_json(setting.value)
    except ValueError:
        logger.exception("Failed to parse supply norms from settings, falling back to defaults")
        _config = default_config()


async def _persist(config: SupplyNormsConfig) -> None:
    from database.models import Setting

    value = config.model_dump_json()
    setting = await Setting.find_one(Setting.key == SETTING_KEY)
    if setting:
        setting.value = value
        await setting.save()
    else:
        await Setting(key=SETTING_KEY, value=value).create()


async def _update(mutator: Callable[[SupplyNormsConfig], T]) -> T:
    global _config
    async with _lock:
        new_config = _config.model_copy(deep=True)
        result = mutator(new_config)
        await _persist(new_config)
        _config = new_config
        return result


def is_closed(division_id: int | None) -> bool:
    return division_id is not None and division_id in _config.closed_divisions


def norms_for(division_id: int) -> list[SupplyNorm]:
    return list(_config.norms.get(division_id, []))


def find_norm(division_id: int | None, rank: int | None) -> SupplyNorm | None:
    if division_id is None or rank is None:
        return None
    for norm in _config.norms.get(division_id, []):
        if norm.covers(rank):
            return norm
    return None


def get_norm(division_id: int, min_rank: int) -> SupplyNorm | None:
    for norm in _config.norms.get(division_id, []):
        if norm.min_rank == min_rank:
            return norm
    return None


def norm_for_user(user) -> SupplyNorm | None:
    if user is None:
        return None
    return find_norm(user.division, user.rank)


def division_label(division_id: int | None) -> str:
    from database import divisions

    division = divisions.get_division(division_id) if division_id is not None else None
    return division.abbreviation if division else f"подразделение #{division_id}"


def norm_title(division_id: int, norm: SupplyNorm) -> str:
    return f"{division_label(division_id)}, {norm.rank_range}"


def ensure_division_open(user) -> None:
    if user is not None and is_closed(user.division):
        raise ServiceError(f"❌ Склад для подразделения {division_label(user.division)} не выдаётся.")


def _check(qty: int, limit: int | None, what: str, title: str) -> None:
    if limit is not None and qty > limit:
        if limit == 0:
            raise ServiceError(f"❌ Норма ({title}): {what} не выдаются.")
        raise ServiceError(f"❌ Норма ({title}): {what} — максимум {limit} шт.")


def validate_items(items: dict[str, int], norm: SupplyNorm, title: str) -> None:
    weapons = {name: qty for name, qty in items.items() if name in WEAPONS and qty > 0}

    if norm.weapon_list is not None:
        banned = [name for name in weapons if name not in norm.weapon_list]
        if banned:
            allowed = ", ".join(norm.weapon_list) or "—"
            raise ServiceError(f"❌ Норма ({title}): не положено — {', '.join(banned)}. Разрешено: {allowed}.")

    _check(sum(weapons.values()), norm.weapons, "оружие", title)

    heavy = items.get(HEAVY_ARMOR, 0)
    medium = items.get(MEDIUM_ARMOR, 0)
    if norm.has_armor_limit and heavy > 0 and medium > 0:
        raise ServiceError(f"❌ Норма ({title}): за одну выдачу — только один тип бронежилетов, тяжёлые или средние.")
    _check(heavy, norm.heavy_armor, "тяжёлые бронежилеты", title)
    _check(medium, norm.medium_armor, "средние бронежилеты", title)

    medkits = sum(items.get(name, 0) for name in MEDKITS)
    _check(medkits, norm.medkits, "аптечки (армейские и комплекты мед. помощи вместе)", title)
    _check(items.get(PAINKILLER, 0), norm.painkillers, "обезболивающее", title)
    _check(items.get(DEFIBRILLATOR, 0), norm.defibs, "дефибрилляторы", title)


def validate_for_user(items: dict[str, int], user) -> None:
    if user is None:
        return
    ensure_division_open(user)
    norm = norm_for_user(user)
    if norm is not None:
        validate_items(items, norm, norm_title(user.division, norm))


def _limit_text(limit: int | None, unit: str = "") -> str:
    if limit is None:
        return "без лимита"
    if limit == 0:
        return "не выдаётся"
    return f"до {limit}{unit}"


def describe(norm: SupplyNorm, *, skip_unlimited: bool = False, full_weapon_list: bool = True) -> list[str]:
    lines = []

    if norm.weapons is not None or norm.weapon_list is not None or not skip_unlimited:
        if norm.weapon_list is None:
            kind = "любое"
        elif full_weapon_list:
            kind = ", ".join(norm.weapon_list) or "—"
        else:
            kind = f"из перечня ({len(norm.weapon_list)} вид.)"
        lines.append(f"🔫 Оружие: {_limit_text(norm.weapons, ' ед.')} · {kind}")

    if norm.has_armor_limit or not skip_unlimited:
        lines.append(
            f"🦺 Бронежилеты: тяжёлые {_limit_text(norm.heavy_armor)} или средние {_limit_text(norm.medium_armor)}"
            + (" (один тип за выдачу)" if norm.has_armor_limit else "")
        )

    for limit, text in (
        (norm.medkits, "🩹 Аптечки (армейские + комплекты)"),
        (norm.painkillers, "💊 Обезболивающее"),
        (norm.defibs, "⚡ Дефибрилляторы"),
    ):
        if limit is not None or not skip_unlimited:
            lines.append(f"{text}: {_limit_text(limit)}")

    return lines


def item_hint(item: str, norm: SupplyNorm | None) -> str | None:
    if norm is not None:
        if item in WEAPONS and norm.weapons is not None:
            return f"оружия всего {_limit_text(norm.weapons, ' ед.')}"
        if item == HEAVY_ARMOR and norm.heavy_armor is not None:
            return f"{_limit_text(norm.heavy_armor)}, без средних"
        if item == MEDIUM_ARMOR and norm.medium_armor is not None:
            return f"{_limit_text(norm.medium_armor)}, без тяжёлых"
        if item in MEDKITS and norm.medkits is not None:
            other = "комплектами" if item == ARMY_MEDKIT else "арм. аптечками"
            return f"{_limit_text(norm.medkits)} вместе с {other}"
        if item == PAINKILLER and norm.painkillers is not None:
            return _limit_text(norm.painkillers)
        if item == DEFIBRILLATOR and norm.defibs is not None:
            return _limit_text(norm.defibs)

    if item in SUPPLY_LIMITS:
        return _limit_text(SUPPLY_LIMITS[item])
    return None


def allowed_items(category: str, norm: SupplyNorm | None) -> list[str]:
    items = SUPPLY_ITEMS[category]
    if category == "Оружие" and norm is not None and norm.weapon_list is not None:
        return [item for item in items if item in norm.weapon_list]
    return list(items)


def general_limits_text() -> str:
    return (
        f"оружие {SUPPLY_LIMITS['Оружие']}, бронежилеты {SUPPLY_LIMITS['Броня']}, "
        f"медикаменты {SUPPLY_LIMITS['Медикаменты']} (арм. аптечки {SUPPLY_LIMITS[ARMY_MEDKIT]}, "
        f"обезбол. {SUPPLY_LIMITS[PAINKILLER]}, дефибр. {SUPPLY_LIMITS[DEFIBRILLATOR]}), "
        f"материалы {SUPPLY_LIMITS['Материалы']}"
    )


def _require(config: SupplyNormsConfig, division_id: int, min_rank: int) -> SupplyNorm:
    for norm in config.norms.get(division_id, []):
        if norm.min_rank == min_rank:
            return norm
    raise ServiceError("❌ Диапазон не найден — возможно, его уже изменили или удалили. Откройте подразделение заново.")


def _check_overlap(config: SupplyNormsConfig, division_id: int, min_rank: int, max_rank: int,
                   exclude: SupplyNorm | None = None) -> None:
    for other in config.norms.get(division_id, []):
        if other is not exclude and other.overlaps(min_rank, max_rank):
            raise ServiceError(f"❌ Пересекается с диапазоном «{other.rank_range}». Сначала сузьте его.")


async def set_closed(division_id: int, closed: bool) -> None:
    def mutate(config: SupplyNormsConfig) -> None:
        if closed and division_id not in config.closed_divisions:
            config.closed_divisions.append(division_id)
        elif not closed and division_id in config.closed_divisions:
            config.closed_divisions.remove(division_id)

    await _update(mutate)


async def add_norm(division_id: int) -> SupplyNorm:
    def mutate(config: SupplyNormsConfig) -> SupplyNorm:
        norms = config.norms.setdefault(division_id, [])
        if len(norms) >= MAX_NORMS_PER_DIVISION:
            raise ServiceError(f"❌ Не больше {MAX_NORMS_PER_DIVISION} диапазонов на подразделение.")
        free = next((rank for rank in NORM_RANKS if not any(n.covers(rank) for n in norms)), None)
        if free is None:
            raise ServiceError("❌ Все звания уже распределены по диапазонам — сначала сузьте существующий.")
        norm = SupplyNorm(min_rank=free, max_rank=free)
        norms.append(norm)
        norms.sort(key=lambda n: n.min_rank)
        return norm

    return await _update(mutate)


async def set_ranks(division_id: int, min_rank_key: int, min_rank: int, max_rank: int) -> None:
    if min_rank not in NORM_RANKS or max_rank not in NORM_RANKS:
        raise ServiceError(f"❌ Нормы задаются со звания {RANKS[MIN_NORM_RANK]}.")
    if min_rank > max_rank:
        raise ServiceError("❌ Звание «от» не может быть старше звания «до».")

    def mutate(config: SupplyNormsConfig) -> None:
        norm = _require(config, division_id, min_rank_key)
        _check_overlap(config, division_id, min_rank, max_rank, exclude=norm)
        norm.min_rank, norm.max_rank = min_rank, max_rank
        config.norms[division_id].sort(key=lambda n: n.min_rank)

    await _update(mutate)


async def set_limits(division_id: int, min_rank_key: int, limits: dict[str, int | None]) -> None:
    for field, value in limits.items():
        if field not in LIMIT_FIELDS:
            raise ValueError(f"Unknown norm field: {field}")
        if value is None:
            continue
        name, cap = LIMIT_FIELDS[field]
        if value < 0:
            raise ServiceError(f"❌ {name}: число не может быть отрицательным.")
        if value > cap:
            raise ServiceError(f"❌ {name}: общий лимит — {cap}, выше норма не сработает.")

    def mutate(config: SupplyNormsConfig) -> None:
        norm = _require(config, division_id, min_rank_key)
        for field, value in limits.items():
            setattr(norm, field, value)

    await _update(mutate)


async def set_weapon_list(division_id: int, min_rank_key: int, weapon_list: list[str] | None) -> None:
    if weapon_list is not None:
        unknown = [name for name in weapon_list if name not in WEAPONS]
        if unknown:
            raise ServiceError(f"❌ Неизвестное оружие: {', '.join(unknown)}.")
        weapon_list = [name for name in WEAPONS if name in weapon_list]

    def mutate(config: SupplyNormsConfig) -> None:
        _require(config, division_id, min_rank_key).weapon_list = weapon_list

    await _update(mutate)


async def delete_norm(division_id: int, min_rank_key: int) -> None:
    def mutate(config: SupplyNormsConfig) -> None:
        norm = _require(config, division_id, min_rank_key)
        config.norms[division_id].remove(norm)
        if not config.norms[division_id]:
            del config.norms[division_id]

    await _update(mutate)