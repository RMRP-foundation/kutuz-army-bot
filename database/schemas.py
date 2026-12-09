"""Pydantic-схемы и enum'ы, которые лежат внутри таблиц (JSONB / строковые колонки)."""
import datetime
from enum import Enum

import discord
from pydantic import BaseModel

from core.constants import Privilege, RoleType  # noqa: F401


class Position(BaseModel):
    name: str
    role_id: int
    privilege: Privilege = Privilege.DEFAULT


class Blacklist(BaseModel):
    initiator: int
    reason: str
    evidence: str
    ends_at: datetime.datetime | None = None

    def __bool__(self):
        if self.ends_at is None:
            return True
        return discord.utils.utcnow() < self.ends_at


class RoleData(BaseModel):
    full_name: str
    static_id: int


class ExtendedRoleData(BaseModel):
    full_name: str
    static_id: int
    faction: str
    rank_position: str
    purpose: str | None = None
    certificate_link: str | None = None


class ReinstatementData(BaseModel):
    full_name: str
    all_documents: str
    army_pass: str


class DismissalType(str, Enum):
    PJS = "ПСЖ"
    TRANSFER = "Перевод"
    AUTO = "Потеря спец. связи"


class LogisticsType(str, Enum):
    ORBITA = "РЛС \"Орбита\""
    OBJECT7 = "Объект 7"
    WAREHOUSE = "Военные склады"


class LeaveType(str, Enum):
    IC = "IC"
    OOC = "OOC"