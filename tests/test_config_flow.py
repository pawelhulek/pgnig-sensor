"""Tests for PGNIG config flow with mocked API."""
from unittest.mock import patch, MagicMock
import pytest
from homeassistant import config_entries, data_entry_flow
from homeassistant.const import CONF_USERNAME, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.pgnig_gas_sensor.auth.exceptions import (
    MfaRequired,
    MfaSessionExpiredError,
)
from custom_components.pgnig_gas_sensor.const import (
    AUTH_METHOD_ORLEN_ID,
    DOMAIN,
    CONF_AUTH_METHOD,
    CONF_ORLEN_SESSION,
    DEFAULT_AUTH_METHOD,
    CONF_MFA_CODE,
    CONF_MFA_ENABLED,
)
from custom_components.pgnig_gas_sensor.config_flow import PGNIGGasConfigFlow


@pytest.fixture(autouse=True)
def auto_enable(enable_custom_integrations):
    yield


async def test_orlen_session_is_stored_when_it_is_a_mapping(hass: HomeAssistant):
    flow = PGNIGGasConfigFlow()
    flow._authenticated_api = MagicMock()
    flow._authenticated_api.export_orlen_session.return_value = {
        "device_id": "abc",
        "cookies": [],
    }

    data = flow._with_orlen_session({CONF_USERNAME: "u"})

    assert data[CONF_ORLEN_SESSION] == {"device_id": "abc", "cookies": []}


@pytest.mark.parametrize("session", [None, {}, MagicMock(), "not-a-dict", 42])
async def test_non_mapping_orlen_session_is_never_stored(hass: HomeAssistant, session):
    """Entry data goes to .storage as JSON — a non-mapping would break the write."""
    flow = PGNIGGasConfigFlow()
    flow._authenticated_api = MagicMock()
    flow._authenticated_api.export_orlen_session.return_value = session

    data = flow._with_orlen_session({CONF_USERNAME: "u"})

    assert CONF_ORLEN_SESSION not in data
    assert data == {CONF_USERNAME: "u"}


async def test_created_entry_data_is_json_serializable(hass: HomeAssistant):
    """Regression: a mocked/opaque session must not end up in the config entry."""
    import json

    with patch("custom_components.pgnig_gas_sensor.config_flow.PgnigApi") as MockApi:
        MockApi.return_value = MagicMock()

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_AUTH_METHOD: AUTH_METHOD_ORLEN_ID,
                CONF_USERNAME: "test@user.pl",
                CONF_PASSWORD: "testpass",
            },
        )

        assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
        json.dumps(result["data"])


async def test_form_start(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] == data_entry_flow.FlowResultType.FORM
    assert result["step_id"] == "user"
    assert CONF_USERNAME in result["data_schema"].schema
    assert CONF_PASSWORD in result["data_schema"].schema


async def test_form_creates_entry_on_success(hass: HomeAssistant):
    with patch(
        "custom_components.pgnig_gas_sensor.config_flow.PgnigApi"
    ) as MockApi:
        mock_api = MagicMock()
        MockApi.return_value = mock_api

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_AUTH_METHOD: DEFAULT_AUTH_METHOD,
                CONF_USERNAME: "test@user.pl",
                CONF_PASSWORD: "testpass",
            },
        )
        assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
        assert result["title"] == "Pgnig sensor"
        assert result["data"][CONF_USERNAME] == "test@user.pl"
        assert result["data"][CONF_PASSWORD] == "testpass"
        assert result["data"][CONF_AUTH_METHOD] == DEFAULT_AUTH_METHOD
        assert result["data"][CONF_MFA_ENABLED] is False
        mock_api.login.assert_called_once()


async def test_form_shows_error_on_failure(hass: HomeAssistant):
    with patch(
        "custom_components.pgnig_gas_sensor.config_flow.PgnigApi"
    ) as MockApi:
        mock_api = MagicMock()
        mock_api.login.side_effect = RuntimeError("Login failed")
        MockApi.return_value = mock_api

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_AUTH_METHOD: DEFAULT_AUTH_METHOD,
                CONF_USERNAME: "test@user.pl",
                CONF_PASSWORD: "badpass",
            },
        )
        assert result["type"] == data_entry_flow.FlowResultType.FORM
        assert result["errors"]["base"] == "verify_connection_failed"


async def test_reauth_updates_entry(hass: HomeAssistant):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: "old@user.pl",
            CONF_PASSWORD: "oldpass",
            CONF_AUTH_METHOD: DEFAULT_AUTH_METHOD,
        },
        entry_id="test_entry_id",
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.pgnig_gas_sensor.config_flow.PgnigApi"
    ) as MockApi:
        mock_api = MagicMock()
        MockApi.return_value = mock_api

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_REAUTH,
                "entry_id": entry.entry_id,
            },
        )
        assert result["type"] == data_entry_flow.FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_USERNAME: "new@user.pl",
                CONF_PASSWORD: "newpass",
            },
        )
        assert result["type"] == data_entry_flow.FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"
        assert entry.data[CONF_USERNAME] == "new@user.pl"
        assert entry.data[CONF_PASSWORD] == "newpass"
        assert entry.data[CONF_MFA_ENABLED] is False


async def test_reauth_shows_error_on_failure(hass: HomeAssistant):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: "old@user.pl",
            CONF_PASSWORD: "oldpass",
            CONF_AUTH_METHOD: DEFAULT_AUTH_METHOD,
        },
        entry_id="reauth_fail_id",
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.pgnig_gas_sensor.config_flow.PgnigApi"
    ) as MockApi:
        mock_api = MagicMock()
        mock_api.login.side_effect = RuntimeError("Still wrong")
        MockApi.return_value = mock_api

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_REAUTH,
                "entry_id": entry.entry_id,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_USERNAME: "new@user.pl",
                CONF_PASSWORD: "wrongpass",
            },
        )
        assert result["type"] == data_entry_flow.FlowResultType.FORM
        assert result["errors"]["base"] == "verify_connection_failed"


async def test_reconfigure_updates_entry(hass: HomeAssistant):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: "old@user.pl",
            CONF_PASSWORD: "oldpass",
            CONF_AUTH_METHOD: DEFAULT_AUTH_METHOD,
        },
        entry_id="reconfigure_test_id",
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.pgnig_gas_sensor.config_flow.PgnigApi"
    ) as MockApi:
        mock_api = MagicMock()
        MockApi.return_value = mock_api

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )
        assert result["type"] == data_entry_flow.FlowResultType.FORM
        assert result["step_id"] == "reconfigure"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_AUTH_METHOD: DEFAULT_AUTH_METHOD,
                CONF_USERNAME: "updated@user.pl",
                CONF_PASSWORD: "updatedpass",
            },
        )
        assert result["type"] == data_entry_flow.FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"
        assert entry.data[CONF_USERNAME] == "updated@user.pl"
        assert entry.data[CONF_PASSWORD] == "updatedpass"
        assert entry.data[CONF_MFA_ENABLED] is False


async def test_reconfigure_shows_error_on_failure(hass: HomeAssistant):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: "old@user.pl",
            CONF_PASSWORD: "oldpass",
            CONF_AUTH_METHOD: DEFAULT_AUTH_METHOD,
        },
        entry_id="reconfigure_fail_id",
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.pgnig_gas_sensor.config_flow.PgnigApi"
    ) as MockApi:
        mock_api = MagicMock()
        mock_api.login.side_effect = RuntimeError("Failed")
        MockApi.return_value = mock_api

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_AUTH_METHOD: DEFAULT_AUTH_METHOD,
                CONF_USERNAME: "bad@user.pl",
                CONF_PASSWORD: "badpass",
            },
        )
        assert result["type"] == data_entry_flow.FlowResultType.FORM
        assert result["errors"]["base"] == "verify_connection_failed"


async def test_reconfigure_aborts_when_no_entry(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": "nonexistent",
        },
    )
    assert result["type"] == data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "no_config_entry"


async def test_import_aborts(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IMPORT},
        data={CONF_USERNAME: "u", CONF_PASSWORD: "p"},
    )
    assert result["type"] == data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "one_instance_at_a_time_please"


async def test_reauth_reuses_the_stored_session(hass: HomeAssistant):
    """Re-login must carry the existing session, not start from scratch.

    The stored session holds the device token Orlen recognises. Logging in
    without it looks like a new device and triggers an SMS challenge every
    time; carrying it lets a still-valid session be restored with no MFA.
    """
    stored = {
        "device_id": "dev-123",
        "cookies": [{"name": "KEYCLOAK_SESSION", "value": "abc"}],
        "token": "tok",
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: "user@example.pl",
            CONF_PASSWORD: "secret",
            CONF_AUTH_METHOD: AUTH_METHOD_ORLEN_ID,
            CONF_ORLEN_SESSION: stored,
        },
        entry_id="reauth_session_entry",
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.pgnig_gas_sensor.config_flow.PgnigApi"
    ) as mock_api_class:
        mock_api_class.return_value = MagicMock()
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_REAUTH,
                "entry_id": entry.entry_id,
            },
        )
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_USERNAME: "user@example.pl",
                CONF_PASSWORD: "secret",
            },
        )

    assert mock_api_class.call_args.kwargs.get("session_data") == stored


# --- re-authentication waits for the user -------------------------------


def _entry(hass: HomeAssistant, username: str = "user@example.pl", **data) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: username,
            CONF_PASSWORD: "saved-password",
            CONF_AUTH_METHOD: AUTH_METHOD_ORLEN_ID,
            **data,
        },
    )
    entry.add_to_hass(hass)
    return entry


async def _start_reauth(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    """Start re-authentication exactly the way Home Assistant does."""
    entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    return flows[0]


async def test_reauth_does_not_log_in_until_the_user_confirms(hass: HomeAssistant):
    """Home Assistant starts reauth by itself, and a login attempt costs an SMS.

    It passes the stored entry data to the first step. Treating that as form
    input sent the user a code nobody had asked for, which had usually expired
    by the time they opened the form.
    """
    entry = _entry(hass)
    with patch("custom_components.pgnig_gas_sensor.config_flow.PgnigApi") as api_class:
        flow = await _start_reauth(hass, entry)
        api_class.assert_not_called()
    assert flow["step_id"] == "reauth_confirm"


async def test_reauth_reuses_the_saved_password_when_left_blank(hass: HomeAssistant):
    """After an expired session the password is still right; don't ask for it."""
    entry = _entry(hass)
    with patch("custom_components.pgnig_gas_sensor.config_flow.PgnigApi") as api_class:
        api_class.return_value = MagicMock()
        flow = await _start_reauth(hass, entry)
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], user_input={CONF_USERNAME: "user@example.pl"}
        )
    assert result["reason"] == "reauth_successful"
    assert api_class.call_args.args[1] == "saved-password"
    assert entry.data[CONF_PASSWORD] == "saved-password"


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param({CONF_USERNAME: "other@example.pl"}, id="username"),
        pytest.param(
            {CONF_USERNAME: "user@example.pl", CONF_AUTH_METHOD: DEFAULT_AUTH_METHOD},
            id="auth_method",
        ),
    ],
)
async def test_reauth_needs_a_password_for_a_different_login(
    hass: HomeAssistant, changed
):
    """The saved password belongs to one login; never try it against another."""
    entry = _entry(hass)
    with patch("custom_components.pgnig_gas_sensor.config_flow.PgnigApi") as api_class:
        flow = await _start_reauth(hass, entry)
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], user_input=changed
        )
        api_class.assert_not_called()
    assert result["errors"] == {CONF_PASSWORD: "password_required"}


# --- one entry per account ----------------------------------------------


@pytest.mark.parametrize("username", ["user@example.pl", " User@Example.PL "])
async def test_same_account_cannot_be_added_twice(hass: HomeAssistant, username):
    _entry(hass)
    with patch("custom_components.pgnig_gas_sensor.config_flow.PgnigApi") as api_class:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_AUTH_METHOD: DEFAULT_AUTH_METHOD,
                CONF_USERNAME: username,
                CONF_PASSWORD: "x",
            },
        )
        # Checked before logging in, so a duplicate never costs an SMS either.
        api_class.assert_not_called()
    assert result["type"] == data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    "source", [config_entries.SOURCE_REAUTH, config_entries.SOURCE_RECONFIGURE]
)
async def test_entry_cannot_be_switched_to_an_account_already_in_use(
    hass: HomeAssistant, source
):
    _entry(hass, "first@example.pl")
    second = _entry(hass, "second@example.pl")
    with patch("custom_components.pgnig_gas_sensor.config_flow.PgnigApi") as api_class:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source, "entry_id": second.entry_id}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: "first@example.pl", CONF_PASSWORD: "x"},
        )
        api_class.assert_not_called()
    assert result["reason"] == "already_configured"
    assert second.data[CONF_USERNAME] == "second@example.pl"


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        (config_entries.SOURCE_REAUTH, "reauth_successful"),
        (config_entries.SOURCE_RECONFIGURE, "reconfigure_successful"),
    ],
)
async def test_an_existing_duplicate_can_still_log_in_again(
    hass: HomeAssistant, source, reason
):
    """Installs that already have a duplicate must not be locked out."""
    _entry(hass)
    duplicate = _entry(hass)
    with patch("custom_components.pgnig_gas_sensor.config_flow.PgnigApi") as api_class:
        api_class.return_value = MagicMock()
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source, "entry_id": duplicate.entry_id}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: "user@example.pl", CONF_PASSWORD: "x"},
        )
    assert result["reason"] == reason


async def test_different_accounts_can_both_be_added(hass: HomeAssistant):
    _entry(hass, "first@example.pl")
    with (
        patch("custom_components.pgnig_gas_sensor.config_flow.PgnigApi") as api_class,
        patch("custom_components.pgnig_gas_sensor.async_setup_entry", return_value=True),
    ):
        api_class.return_value = MagicMock()
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_AUTH_METHOD: DEFAULT_AUTH_METHOD,
                CONF_USERNAME: "second@example.pl",
                CONF_PASSWORD: "x",
            },
        )
    assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY


# --- re-authentication with an SMS code ---------------------------------


async def _reauth_up_to_the_sms_code(hass: HomeAssistant, api_class, entry):
    api_class.return_value.login.side_effect = MfaRequired({"mfa_form_fields": {}})
    flow = await _start_reauth(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], user_input={CONF_USERNAME: entry.data[CONF_USERNAME]}
    )
    assert result["step_id"] == "mfa"
    return result


async def test_reauth_with_sms_code_keeps_the_saved_password(hass: HomeAssistant):
    entry = _entry(hass)
    with patch("custom_components.pgnig_gas_sensor.config_flow.PgnigApi") as api_class:
        result = await _reauth_up_to_the_sms_code(hass, api_class, entry)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_MFA_CODE: "123456"}
        )
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "saved-password"
    assert entry.data[CONF_MFA_ENABLED] is True


async def test_expired_sms_session_returns_to_the_reauth_form(hass: HomeAssistant):
    entry = _entry(hass)
    with patch("custom_components.pgnig_gas_sensor.config_flow.PgnigApi") as api_class:
        result = await _reauth_up_to_the_sms_code(hass, api_class, entry)
        api_class.return_value.complete_mfa.side_effect = MfaSessionExpiredError("gone")
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_MFA_CODE: "123456"}
        )
        assert result["step_id"] == "reauth_confirm"
        assert result["errors"] == {"base": "mfa_session_expired"}

        # The form still works from here, again without retyping the password.
        api_class.return_value.login.side_effect = None
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_USERNAME: entry.data[CONF_USERNAME]}
        )
    assert result["reason"] == "reauth_successful"
