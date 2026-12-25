from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Optional

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.config_entries import ConfigFlow
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME

from .auth import AuthRegistry, new_device_id, stored_device_id
from .auth.exceptions import MfaFailedError, MfaRequired, MfaSessionExpiredError
from .const import (
    AUTH_METHOD_ORLEN_ID,
    CONF_AUTH_METHOD,
    CONF_DEVICE_ID,
    CONF_MFA_CODE,
    CONF_ORLEN_SESSION,
    CONF_MFA_ENABLED,
    DEFAULT_AUTH_METHOD,
    DOMAIN,
)
from .PgnigApi import PgnigApi

_LOGGER = logging.getLogger(__name__)


def _account_key(username: str) -> str:
    """What makes two logins the same Orlen account, however they were typed."""
    return username.strip().casefold()


class PGNIGGasConfigFlow(ConfigFlow, domain=DOMAIN):
    def __init__(self) -> None:
        self._pending_mfa: dict[str, Any] | None = None
        self._login_context: dict[str, Any] | None = None
        self._authenticated_api: PgnigApi | None = None
        # One token for the whole flow: every retry with a new one would look
        # like another unknown device to Orlen.
        self._device_id = new_device_id()

    async def async_step_import(self, import_config):
        return self.async_abort(reason="one_instance_at_a_time_please")

    def _account_in_use(self, username: str, current_username: str = "") -> bool:
        """Whether moving to this account would duplicate an existing entry.

        Two entries for one account would create the same entities twice. The
        login method is ignored on purpose: both lead to the same meters.
        Keeping the current account is always fine, so that an install that
        already has a duplicate can still log in again.
        """
        account = _account_key(username)
        if account == _account_key(current_username):
            return False
        return any(
            _account_key(entry.data.get(CONF_USERNAME, "")) == account
            for entry in self._async_current_entries(include_ignore=False)
        )

    def _reauth_schema(
        self, methods: list, auth_method: str, username: str
    ) -> vol.Schema:
        """Credentials form with the known login filled in and password optional."""
        return vol.Schema(
            {
                vol.Required(CONF_AUTH_METHOD, default=auth_method): vol.In(
                    {method.id: method.name for method in methods}
                ),
                vol.Required(CONF_USERNAME, default=username): cv.string,
                vol.Optional(CONF_PASSWORD): cv.string,
            }
        )

    def _credentials_schema(
        self,
        methods: list,
        auth_method_default: str | None = None,
    ) -> vol.Schema:
        schema_dict: dict[Any, Any] = {}
        if len(methods) > 1:
            options = [(m.id, m.name) for m in methods]
            if auth_method_default is not None:
                schema_dict[vol.Required(CONF_AUTH_METHOD, default=auth_method_default)] = vol.In(
                    dict(options)
                )
            else:
                schema_dict[vol.Required(CONF_AUTH_METHOD)] = vol.In(dict(options))
        schema_dict[vol.Required(CONF_USERNAME)] = cv.string
        schema_dict[vol.Required(CONF_PASSWORD)] = cv.string
        return vol.Schema(schema_dict)

    def _store_login_context(
        self,
        *,
        mode: str,
        username: str,
        password: str,
        auth_method: str,
        entry_id: str | None = None,
        pending_mfa: dict[str, Any],
    ) -> None:
        self._pending_mfa = pending_mfa
        self._login_context = {
            "mode": mode,
            "username": username,
            "password": password,
            "auth_method": auth_method,
            "mfa_enabled": False,
            "entry_id": entry_id,
        }

    async def _perform_login(
        self,
        username: str,
        password: str,
        auth_method: str,
        entry_data: Mapping[str, Any] | None = None,
    ) -> None:
        """Log in, reusing an existing entry's session and device token.

        Orlen recognises an install by its device token. Starting from scratch
        looks like a new device and draws an SMS challenge every time, so
        re-auth and reconfigure hand their entry's data back in.
        """
        stored = entry_data or {}
        self._device_id = stored_device_id(stored) or self._device_id
        api = PgnigApi(
            username,
            password,
            auth_method,
            session_data=stored.get(CONF_ORLEN_SESSION),
            device_id=self._device_id,
        )
        await self.hass.async_add_executor_job(
            lambda: api.login(allow_interactive=True)
        )
        self._authenticated_api = api

    async def _perform_mfa(self, code: str) -> None:
        if not self._pending_mfa or not self._login_context:
            raise RuntimeError("MFA state missing from config flow")

        api = PgnigApi(
            self._login_context["username"],
            self._login_context["password"],
            self._login_context["auth_method"],
            device_id=self._device_id,
        )
        await self.hass.async_add_executor_job(
            api.complete_mfa, self._pending_mfa, code
        )
        self._authenticated_api = api

    def _with_orlen_session(self, data: dict[str, Any]) -> dict[str, Any]:
        """Add the OrlenID session to entry data when there is one to store.

        Config entry data is written to .storage as JSON, so anything that is
        not a plain mapping is dropped rather than breaking the entry write.
        """
        if not self._authenticated_api:
            return data
        session = self._authenticated_api.export_orlen_session()
        if not isinstance(session, Mapping) or not session:
            return data
        return {**data, CONF_ORLEN_SESSION: dict(session)}

    def _entry_data(self) -> dict[str, Any]:
        if not self._login_context:
            raise RuntimeError("Login context missing from config flow")
        return self._with_orlen_session(
            {
                CONF_USERNAME: self._login_context["username"],
                CONF_PASSWORD: self._login_context["password"],
                CONF_AUTH_METHOD: self._login_context["auth_method"],
                CONF_DEVICE_ID: self._device_id,
                CONF_MFA_ENABLED: self._login_context.get("mfa_enabled", False),
            }
        )

    async def _finalize_success(self):
        if not self._login_context:
            raise RuntimeError("Login context missing from config flow")

        mode = self._login_context["mode"]
        data = self._entry_data()
        self._pending_mfa = None
        self._login_context = None
        self._authenticated_api = None

        if mode == "user":
            return self.async_create_entry(title="Pgnig sensor", data=data)

        entry_id = self.context.get("entry_id")
        config_entry = (
            self.hass.config_entries.async_get_entry(entry_id) if entry_id else None
        )
        if config_entry is None:
            return self.async_abort(reason="no_config_entry")

        self.hass.config_entries.async_update_entry(config_entry, data=data)
        await self.hass.config_entries.async_reload(config_entry.entry_id)
        if mode == "reauth":
            return self.async_abort(reason="reauth_successful")
        return self.async_abort(reason="reconfigure_successful")

    async def _handle_login_exception(
        self,
        exc: Exception,
        *,
        mode: str,
        username: str,
        password: str,
        auth_method: str,
        entry_id: str | None = None,
    ):
        if isinstance(exc, MfaRequired):
            if auth_method != AUTH_METHOD_ORLEN_ID:
                return "verify_connection_failed", "MFA is only supported for OrlenID"
            self._store_login_context(
                mode=mode,
                username=username,
                password=password,
                auth_method=auth_method,
                entry_id=entry_id,
                pending_mfa=exc.pending,
            )
            self._login_context["mfa_enabled"] = True
            return await self.async_step_mfa()

        _LOGGER.exception("Orlen EBOK login failed during %s", mode)
        message = str(exc).strip() or "EBOK Login Failed"
        return "verify_connection_failed", message

    async def _return_to_credentials_after_mfa_expiry(self):
        """Restart config flow from login/password after MFA session was reset."""
        if not self._login_context:
            return self.async_abort(reason="no_config_entry")

        mode = self._login_context["mode"]
        username = self._login_context["username"]
        auth_method = self._login_context["auth_method"]
        entry_id = self._login_context.get("entry_id")
        self._pending_mfa = None

        errors = {"base": "mfa_session_expired"}
        description_placeholders = {
            "error_info": (
                "The MFA session expired (for example after several wrong codes). "
                "Log in again with username and password, then enter the latest SMS code."
            )
        }
        methods = AuthRegistry.list()

        if mode == "user":
            return self.async_show_form(
                step_id="user",
                data_schema=self._credentials_schema(methods),
                errors=errors,
                description_placeholders=description_placeholders,
            )

        current_method = auth_method
        config_entry = None
        if entry_id:
            config_entry = self.hass.config_entries.async_get_entry(entry_id)
            if config_entry:
                current_method = config_entry.data.get(CONF_AUTH_METHOD, auth_method)

        if mode == "reauth":
            return self.async_show_form(
                step_id="reauth_confirm",
                data_schema=self._reauth_schema(methods, current_method, username),
                errors=errors,
                description_placeholders=description_placeholders,
            )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self._credentials_schema(methods, current_method),
            errors=errors,
            description_placeholders=description_placeholders,
        )

    async def async_step_mfa(self, user_input: Optional[dict[str, Any]] = None):
        errors: dict[str, str] = {}
        description_placeholders = {"error_info": ""}

        if self._pending_mfa is None or self._login_context is None:
            return self.async_abort(reason="no_config_entry")

        if user_input is not None:
            try:
                await self._perform_mfa(user_input[CONF_MFA_CODE])
                return await self._finalize_success()
            except MfaSessionExpiredError as exc:
                return await self._return_to_credentials_after_mfa_expiry()
            except MfaFailedError as exc:
                errors = {"base": "mfa_failed"}
                description_placeholders = {"error_info": str(exc)}
            except Exception as exc:
                _LOGGER.exception("OrlenID MFA verification failed")
                errors = {"base": "mfa_failed"}
                description_placeholders = {"error_info": str(exc) or "MFA verification failed"}

        return self.async_show_form(
            step_id="mfa",
            data_schema=vol.Schema({vol.Required(CONF_MFA_CODE): cv.string}),
            errors=errors,
            description_placeholders=description_placeholders,
        )

    async def async_step_user(self, user_input: Optional[dict[str, Any]] = None):
        errors: dict[str, str] = {}
        description_placeholders = {"error_info": ""}
        methods = AuthRegistry.list()

        if user_input is not None:
            auth_method = user_input.get(CONF_AUTH_METHOD, DEFAULT_AUTH_METHOD)
            username = user_input[CONF_USERNAME].strip()
            password = user_input[CONF_PASSWORD]
            if self._account_in_use(username):
                return self.async_abort(reason="already_configured")
            try:
                await self._perform_login(username, password, auth_method)
                data = self._with_orlen_session(
                    {
                        CONF_USERNAME: username,
                        CONF_PASSWORD: password,
                        CONF_AUTH_METHOD: auth_method,
                        CONF_DEVICE_ID: self._device_id,
                        CONF_MFA_ENABLED: False,
                    }
                )
                return self.async_create_entry(
                    title="Pgnig sensor",
                    data=data,
                )
            except Exception as exc:
                result = await self._handle_login_exception(
                    exc,
                    mode="user",
                    username=username,
                    password=password,
                    auth_method=auth_method,
                )
                if not isinstance(result, tuple):
                    return result
                errors = {"base": result[0]}
                description_placeholders = {"error_info": result[1]}

        return self.async_show_form(
            step_id="user",
            data_schema=self._credentials_schema(methods),
            errors=errors,
            description_placeholders=description_placeholders,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any] | None = None):
        """Entry point Home Assistant calls on its own, without the user.

        It passes the stored entry data, which must not be mistaken for a filled
        in form: logging in here sends an SMS code before anyone is looking.
        """
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: Optional[dict[str, Any]] = None
    ):
        errors: dict[str, str] = {}
        description_placeholders = {"error_info": ""}
        methods = AuthRegistry.list()
        entry_id = self.context.get("entry_id")
        config_entry = (
            self.hass.config_entries.async_get_entry(entry_id) if entry_id else None
        )

        if config_entry is None:
            return self.async_abort(reason="no_config_entry")

        current_method = config_entry.data.get(CONF_AUTH_METHOD, DEFAULT_AUTH_METHOD)
        current_username = config_entry.data.get(CONF_USERNAME, "")

        if user_input is not None:
            auth_method = user_input.get(CONF_AUTH_METHOD, current_method)
            username = user_input[CONF_USERNAME].strip()
            password = user_input.get(CONF_PASSWORD)
            if self._account_in_use(username, current_username):
                return self.async_abort(reason="already_configured")

            same_login = (
                auth_method == current_method
                and _account_key(username) == _account_key(current_username)
            )
            if not password and not same_login:
                return self.async_show_form(
                    step_id="reauth_confirm",
                    data_schema=self._reauth_schema(methods, auth_method, username),
                    errors={CONF_PASSWORD: "password_required"},
                    description_placeholders=description_placeholders,
                )
            # An expired session says nothing against the saved password.
            password = password or config_entry.data[CONF_PASSWORD]
            try:
                await self._perform_login(
                    username, password, auth_method,
                    entry_data=config_entry.data,
                )
                data = self._with_orlen_session(
                    {
                        **config_entry.data,
                        CONF_USERNAME: username,
                        CONF_PASSWORD: password,
                        CONF_AUTH_METHOD: auth_method,
                        CONF_DEVICE_ID: self._device_id,
                        CONF_MFA_ENABLED: False,
                    }
                )
                self.hass.config_entries.async_update_entry(
                    config_entry,
                    data=data,
                )
                await self.hass.config_entries.async_reload(entry_id)
                return self.async_abort(reason="reauth_successful")
            except Exception as exc:
                result = await self._handle_login_exception(
                    exc,
                    mode="reauth",
                    username=username,
                    password=password,
                    auth_method=auth_method,
                    entry_id=entry_id,
                )
                if not isinstance(result, tuple):
                    return result
                errors = {"base": result[0]}
                description_placeholders = {"error_info": result[1]}

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self._reauth_schema(methods, current_method, current_username),
            errors=errors,
            description_placeholders=description_placeholders,
        )

    async def async_step_reconfigure(self, user_input: Optional[dict[str, Any]] = None):
        methods = AuthRegistry.list()
        entry_id = self.context.get("entry_id")
        config_entry = (
            self.hass.config_entries.async_get_entry(entry_id) if entry_id else None
        )

        if config_entry is None:
            return self.async_abort(reason="no_config_entry")

        errors: dict[str, str] = {}
        description_placeholders = {"error_info": ""}
        current_method = config_entry.data.get(CONF_AUTH_METHOD, DEFAULT_AUTH_METHOD)

        if user_input is not None:
            auth_method = user_input.get(CONF_AUTH_METHOD, current_method)
            username = user_input[CONF_USERNAME].strip()
            password = user_input[CONF_PASSWORD]
            if self._account_in_use(username, config_entry.data.get(CONF_USERNAME, "")):
                return self.async_abort(reason="already_configured")
            try:
                await self._perform_login(
                    username, password, auth_method,
                    entry_data=config_entry.data,
                )
                data = self._with_orlen_session(
                    {
                        CONF_USERNAME: username,
                        CONF_PASSWORD: password,
                        CONF_AUTH_METHOD: auth_method,
                        CONF_DEVICE_ID: self._device_id,
                        CONF_MFA_ENABLED: False,
                    }
                )
                self.hass.config_entries.async_update_entry(
                    config_entry,
                    data=data,
                )
                await self.hass.config_entries.async_reload(config_entry.entry_id)
                return self.async_abort(reason="reconfigure_successful")
            except Exception as exc:
                result = await self._handle_login_exception(
                    exc,
                    mode="reconfigure",
                    username=username,
                    password=password,
                    auth_method=auth_method,
                    entry_id=entry_id,
                )
                if not isinstance(result, tuple):
                    return result
                errors = {"base": result[0]}
                description_placeholders = {"error_info": result[1]}

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self._credentials_schema(methods, current_method),
            errors=errors,
            description_placeholders=description_placeholders,
        )
