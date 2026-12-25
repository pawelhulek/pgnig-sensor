"""Meters ("PPG") on an Orlen EBOK account."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .parsing import optional, parse_list, required, to_datetime


@dataclass
class PpgListElement:
    id_ppg: str | None
    meter_number: str
    contract_number: str | None
    has_t12: bool | None
    reading_added: bool | None
    tariff: str | None
    has_history: bool | None
    type: str | None
    id_local: int
    client_number: int | None
    installation_number: str | None
    color: str | None
    agreement_name: str | None
    can_create_home_assistant: bool | None
    add_reading_mode: str | None
    is_in_migration: bool | None
    is_in_migration_rk: bool | None
    is_in_migration_rw: bool | None
    is_company: bool | None

    @staticmethod
    def from_dict(obj: Mapping[str, Any]) -> PpgListElement:
        return PpgListElement(
            id_ppg=optional(obj, "IdPPG", str),
            meter_number=required(obj, "MeterNumber", str),
            contract_number=optional(obj, "ContractNumber", str),
            has_t12=optional(obj, "HasT12", bool),
            reading_added=optional(obj, "ReadingAdded", bool),
            tariff=optional(obj, "Tariff", str),
            has_history=optional(obj, "HasHistory", bool),
            type=optional(obj, "Type", str),
            id_local=required(obj, "IdLocal", int),
            client_number=optional(obj, "ClientNumber", int),
            installation_number=optional(obj, "InstallationNumber", str),
            color=optional(obj, "Color", str),
            agreement_name=optional(obj, "AgreementName", str),
            can_create_home_assistant=optional(obj, "CanCreateHomeAssistant", bool),
            add_reading_mode=optional(obj, "AddReadingMode", str),
            is_in_migration=optional(obj, "IsInMigration", bool),
            is_in_migration_rk=optional(obj, "IsInMigrationRK", bool),
            is_in_migration_rw=optional(obj, "IsInMigrationRW", bool),
            is_company=optional(obj, "IsCompany", bool),
        )


@dataclass
class PpgList:
    ppg_list: list[PpgListElement]
    code: int | None
    message: str | None
    display_to_end_user: bool | None
    end_user_message: str | None
    token_expire_date: datetime | None
    token_expire_date_utc: datetime | None


def ppg_list_from_dict(reply: Any) -> PpgList:
    return PpgList(
        ppg_list=parse_list(reply, "PpgList", PpgListElement.from_dict),
        code=optional(reply, "Code", int),
        message=optional(reply, "Message", str),
        display_to_end_user=optional(reply, "DisplayToEndUser", bool),
        end_user_message=optional(reply, "EndUserMessage", str),
        token_expire_date=optional(reply, "TokenExpireDate", to_datetime),
        token_expire_date_utc=optional(reply, "TokenExpireDateUtc", to_datetime),
    )
