"""Orlen's replies change without notice; only what we use may be required."""
from __future__ import annotations

import copy
from datetime import datetime
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests

from custom_components.pgnig_gas_sensor.Invoices import invoices_from_dict
from custom_components.pgnig_gas_sensor.parsing import ApiFormatError, ApiResponseError
from custom_components.pgnig_gas_sensor.PgnigApi import PgnigApi
from custom_components.pgnig_gas_sensor.PgpList import ppg_list_from_dict
from custom_components.pgnig_gas_sensor.PpgReadingForMeter import (
    ppg_reading_for_meter_from_dict,
)

# Each reply holds only the fields the integration cannot work without.
CASES = {
    "meters": (
        ppg_list_from_dict,
        "PpgList",
        {"MeterNumber": "M1", "IdLocal": "42"},
        lambda parsed: parsed.ppg_list,
    ),
    "readings": (
        ppg_reading_for_meter_from_dict,
        "MeterReadings",
        {"Value": 123, "ReadingDateUtc": "2026-05-01T00:00:00"},
        lambda parsed: parsed.meter_readings,
    ),
    "invoices": (
        invoices_from_dict,
        "InvoicesList",
        {"IdPP": "42", "Date": "2026-05-01T00:00:00", "IsPaid": False},
        lambda parsed: parsed.invoices_list,
    ),
}

REQUIRED_FIELDS = [
    (name, field) for name, (_, _, item, _) in CASES.items() for field in item
]


def _reply(name: str, **overrides: Any) -> dict[str, Any]:
    _, list_key, item, _ = CASES[name]
    return {list_key: [copy.deepcopy(item)], "Code": 0, **overrides}


@pytest.mark.parametrize("name", CASES)
def test_unused_fields_may_be_missing(name):
    parse, _, _, items = CASES[name]
    assert len(items(parse(_reply(name)))) == 1


@pytest.mark.parametrize("name", CASES)
def test_unused_reply_fields_may_be_null_or_set(name):
    parse, _, _, items = CASES[name]
    reply = _reply(name, Message="info", TokenExpireDate=None, TokenExpireDateUtc=None)
    assert len(items(parse(reply))) == 1


@pytest.mark.parametrize(("name", "field"), REQUIRED_FIELDS)
def test_a_missing_required_field_is_named(name, field):
    """The error has to say what changed; it used to be blank."""
    parse, list_key, _, _ = CASES[name]
    reply = _reply(name)
    del reply[list_key][0][field]
    with pytest.raises(ApiFormatError, match=field):
        parse(reply)


@pytest.mark.parametrize(
    ("name", "field"),
    [("readings", "Value"), ("invoices", "IdPP"), ("invoices", "IsPaid")],
)
def test_a_null_on_one_record_does_not_reject_the_whole_reply(name, field):
    parse, list_key, item, items = CASES[name]
    reply = _reply(name)
    reply[list_key].append({**item, field: None})
    assert len(items(parse(reply))) == 2


@pytest.mark.parametrize("name", CASES)
def test_a_missing_list_is_an_error_not_an_empty_account(name):
    parse, list_key, _, _ = CASES[name]
    with pytest.raises(ApiFormatError, match=list_key):
        parse({"Code": 0})


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("empty", [None, []])
def test_an_error_code_without_data_is_reported(name, empty):
    parse, list_key, _, _ = CASES[name]
    with pytest.raises(ApiResponseError, match="1005"):
        parse({list_key: empty, "Code": 1005, "Message": "boom"})


@pytest.mark.parametrize("name", CASES)
def test_an_empty_list_without_an_error_is_fine(name):
    parse, list_key, _, items = CASES[name]
    assert items(parse({list_key: [], "Code": 0})) == []


def test_values_we_use_are_still_parsed():
    meter = ppg_list_from_dict(_reply("meters")).ppg_list[0]
    assert (meter.meter_number, meter.id_local) == ("M1", 42)
    reading = ppg_reading_for_meter_from_dict(_reply("readings")).meter_readings[0]
    assert (reading.value, reading.reading_date_utc) == (123, datetime(2026, 5, 1))
    invoice = invoices_from_dict(_reply("invoices")).invoices_list[0]
    assert (invoice.id_pp, invoice.is_paid, invoice.is_credit_note) == ("42", False, False)
    assert invoice.amount_to_pay == 0.0


def test_a_web_page_instead_of_data_says_so():
    """Orlen answers a renamed endpoint with its home page and status 200."""
    page = MagicMock(ok=True, status_code=200, text="<!doctype html>")
    page.json.side_effect = requests.exceptions.JSONDecodeError("Expecting value", "", 0)
    auth = MagicMock()
    auth.login.return_value = "token"
    auth.session.get.return_value = page
    with patch(
        "custom_components.pgnig_gas_sensor.PgnigApi.AuthRegistry.get",
        return_value=MagicMock(return_value=auth),
    ):
        api = PgnigApi("user", "pass", "api_login")
    with pytest.raises(ApiFormatError, match="Meter list.*API has probably changed"):
        api.meterList()
