"""The device token: one per install, kept, used by every login, never shown.

Orlen skips the SMS challenge for a device token it already knows, so a login
that presents a new one costs the user a code, and a leaked one is a secret.
"""
from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.pgnig_gas_sensor.const import (
    AUTH_METHOD_ORLEN_ID,
    CONF_AUTH_METHOD,
    CONF_DEVICE_ID,
    CONF_ORLEN_SESSION,
    DEFAULT_AUTH_METHOD,
    DOMAIN,
)
from custom_components.pgnig_gas_sensor.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.pgnig_gas_sensor.PgnigApi import PgnigApi

from .builders import (
    build_meter_list,
    make_invoices_response,
    make_readings_response,
)

CREDENTIALS = {
    CONF_AUTH_METHOD: AUTH_METHOD_ORLEN_ID,
    CONF_USERNAME: "user@example.pl",
    CONF_PASSWORD: "secret",
}
SESSION = {"device_id": "session-device", "cookies": []}


@pytest.fixture(autouse=True)
def auto_enable(enable_custom_integrations):
    yield


@pytest.fixture
def devices_used():
    """Device tokens presented to Orlen, with every network call replaced."""
    used: list[str] = []

    def meter_list(api):
        used.append(api.device_id)
        return build_meter_list()

    with (
        patch.object(PgnigApi, "login", lambda api, **_kwargs: "token"),
        patch.object(PgnigApi, "meterList", meter_list),
        patch.object(PgnigApi, "invoices", lambda api: make_invoices_response([])),
        patch.object(
            PgnigApi, "readingForMeter", lambda api, meter: make_readings_response([])
        ),
    ):
        yield used


@pytest.fixture
def login_devices():
    """Device tokens presented by login attempts, all of which fail."""
    used: list[str] = []

    def login(api, **_kwargs):
        used.append(api.device_id)
        raise RuntimeError("login refused")

    with patch.object(PgnigApi, "login", login):
        yield used


def add_entry(hass: HomeAssistant, **extra) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data={**CREDENTIALS, **extra})
    entry.add_to_hass(hass)
    return entry


async def test_token_is_generated_once_and_survives_a_reload(
    hass: HomeAssistant, devices_used
):
    entry = add_entry(hass, **{CONF_AUTH_METHOD: DEFAULT_AUTH_METHOD})

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.config_entries.async_reload(entry.entry_id)

    assert set(devices_used) == {entry.data[CONF_DEVICE_ID]}


@pytest.mark.parametrize("stored", [{}, {CONF_DEVICE_ID: "outdated"}])
async def test_entry_records_the_token_its_session_uses(
    hass: HomeAssistant, devices_used, stored
):
    entry = add_entry(hass, **{CONF_ORLEN_SESSION: SESSION}, **stored)

    await hass.config_entries.async_setup(entry.entry_id)

    assert set(devices_used) == {"session-device"}
    assert entry.data[CONF_DEVICE_ID] == "session-device"


@pytest.mark.parametrize(
    "source", [config_entries.SOURCE_REAUTH, config_entries.SOURCE_RECONFIGURE]
)
async def test_logging_in_again_presents_the_stored_token(
    hass: HomeAssistant, login_devices, source
):
    entry = add_entry(hass, **{CONF_DEVICE_ID: "entry-device"})

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": source, "entry_id": entry.entry_id},
        data=entry.data if source == config_entries.SOURCE_REAUTH else None,
    )
    for _ in range(2):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=CREDENTIALS
        )

    assert login_devices == ["entry-device", "entry-device"]


async def test_retrying_the_first_login_keeps_one_token(
    hass: HomeAssistant, login_devices
):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    for _ in range(2):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=CREDENTIALS
        )

    assert len(login_devices) == 2
    assert len(set(login_devices)) == 1


async def test_new_entry_keeps_the_token_it_logged_in_with(
    hass: HomeAssistant, devices_used
):
    used: list[str] = []
    with patch.object(
        PgnigApi, "login", lambda api, **_kwargs: used.append(api.device_id)
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={**CREDENTIALS, CONF_AUTH_METHOD: DEFAULT_AUTH_METHOD},
        )

    assert result["data"][CONF_DEVICE_ID] == used[0]


async def test_diagnostics_hide_the_token(hass: HomeAssistant, devices_used):
    """Diagnostics files get attached to public issues."""
    entry = add_entry(hass, **{CONF_DEVICE_ID: "entry-device"})

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert "entry-device" not in str(diagnostics)
    assert devices_used == ["entry-device"]
