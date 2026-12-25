"""Meter readings from Orlen EBOK."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .parsing import optional, parse_list, present, required, to_datetime


def _as_is(value: Any) -> Any:
    return value


@dataclass
class MeterReading:
    status: str | None
    reading_date_local: datetime | None
    reading_date_utc: datetime
    pp_id: int | None
    value: float | None
    value2: Any
    value3: Any
    meter_number: str | None
    region_code: str | None
    wear: float | None
    type: str | None
    color: str | None

    @staticmethod
    def from_dict(obj: Mapping[str, Any]) -> MeterReading:
        return MeterReading(
            status=optional(obj, "Status", str),
            reading_date_local=optional(obj, "ReadingDateLocal", to_datetime),
            reading_date_utc=required(obj, "ReadingDateUtc", to_datetime),
            pp_id=optional(obj, "PpId", int),
            value=present(obj, "Value", _as_is, None),
            value2=optional(obj, "Value2", _as_is),
            value3=optional(obj, "Value3", _as_is),
            meter_number=optional(obj, "MeterNumber", str),
            region_code=optional(obj, "RegionCode", str),
            wear=optional(obj, "Wear", _as_is),
            type=optional(obj, "Type", str),
            color=optional(obj, "Color", str),
        )


@dataclass
class PpgReadingForMeter:
    meter_readings: list[MeterReading]
    code: int | None
    message: str | None
    display_to_end_user: bool | None
    end_user_message: str | None
    token_expire_date: datetime | None
    token_expire_date_utc: datetime | None


def ppg_reading_for_meter_from_dict(reply: Any) -> PpgReadingForMeter:
    return PpgReadingForMeter(
        meter_readings=parse_list(reply, "MeterReadings", MeterReading.from_dict),
        code=optional(reply, "Code", int),
        message=optional(reply, "Message", str),
        display_to_end_user=optional(reply, "DisplayToEndUser", bool),
        end_user_message=optional(reply, "EndUserMessage", str),
        token_expire_date=optional(reply, "TokenExpireDate", to_datetime),
        token_expire_date_utc=optional(reply, "TokenExpireDateUtc", to_datetime),
    )
