import logging
import threading
from datetime import date
from typing import Any, Callable
from urllib.parse import quote

import requests

from .AddReading import ReadingResult, ReadingSubmission, error_message
from .Invoices import invoices_from_dict, Invoices
from .PgpList import PpgList, ppg_list_from_dict
from .PpgReadingForMeter import PpgReadingForMeter, ppg_reading_for_meter_from_dict
from .auth import AuthRegistry
from .auth.exceptions import SessionExpiredError
from .auth.orlen_id import OrlenIDAuth
from .const import AUTH_METHOD_ORLEN_ID, DEFAULT_AUTH_METHOD
from .exceptions import ReadingRejectedError
from .parsing import ApiFormatError

_LOGGER = logging.getLogger(__name__)

devices_list_url = "https://ebok.myorlen.pl/crm/get-ppg-list?api-version=3.0"
readings_url = (
    "https://ebok.myorlen.pl/crm/get-all-ppg-readings-for-meter"
    "?pageSize=10&pageNumber=1&api-version=3.0&idPpg="
)
invoices_url = (
    "https://ebok.myorlen.pl/crm/get-invoices-v2"
    "?pageNumber=1&pageSize=12&api-version=3.0"
)
add_reading_url = "https://ebok.myorlen.pl/crm/add-ppg-reading-v2?api-version=3.0"


def _json(resp: requests.Response, operation: str) -> Any:
    """Decode a reply, naming the likely cause when it is a web page.

    EBOK answers a path it no longer knows with its home page and status 200,
    which otherwise surfaces as "Expecting value: line 1 column 1 (char 0)".
    """
    try:
        return resp.json()
    except ValueError as err:
        raise ApiFormatError(
            f"{operation}: Orlen returned something other than data; "
            "its API has probably changed"
        ) from err


class PgnigApi:
    def __init__(
        self,
        username,
        password,
        auth_method=DEFAULT_AUTH_METHOD,
        session_data=None,
        mfa_enabled=True,
        device_id=None,
    ) -> None:
        self.username = username
        self.password = password
        auth_class = AuthRegistry.get(auth_method)
        if auth_class is None:
            raise ValueError(f"Unknown auth method: {auth_method}")
        self._auth_method = auth_method
        if auth_method == AUTH_METHOD_ORLEN_ID:
            self._auth = auth_class(username, password, session_data=session_data, mfa_enabled=mfa_enabled, device_id=device_id)
        else:
            self._auth = auth_class(username, password, device_id=device_id)
        self._login_lock = threading.RLock()

    @property
    def device_id(self) -> str:
        """The device token Orlen recognises this install by."""
        return self._auth.device_id

    def _api_headers(self, token):
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "AuthToken": token,
        }

    def invalidate_token(self) -> None:
        self._auth.invalidate_token()

    def has_token(self) -> bool:
        """Whether a token is held that API calls can still be attempted with."""
        return bool(self._auth.cached_token)

    def refresh_auth_token(self) -> str:
        """Renew the EBOK API token, keeping the current one if renewal fails.

        The renewal runs on a timer, so a failure is not evidence that the token
        in hand has stopped working - the server-side session it is renewed
        through expires on its own schedule. Dropping the token first turned one
        failed renewal into a re-authentication prompt, and for accounts with
        2FA that means an SMS.
        """
        with self._login_lock:
            previous = self._auth.cached_token
            self.invalidate_token()
            try:
                return self.login(allow_interactive=False)
            except Exception:
                if previous:
                    self._auth.restore_token(previous)
                    _LOGGER.debug(
                        "Token renewal failed; keeping the token already held"
                    )
                raise

    def _request_authenticated(
        self,
        send: Callable[[str], requests.Response],
        operation: str,
    ) -> requests.Response:
        """Run an authenticated request, refreshing the token once on 401."""
        last_response = None
        for attempt in range(2):
            if attempt > 0:
                _LOGGER.debug(
                    "%s returned 401, invalidating token and retrying", operation
                )
                self.invalidate_token()

            token = self.login(allow_interactive=False)
            if not token:
                raise RuntimeError("Login failed - no token received")

            resp = send(token)
            if resp.status_code == 401 and attempt == 0:
                last_response = resp
                continue
            if not resp.ok:
                # Error bodies can echo account data, and the message is shown
                # in the UI, so only the status travels with it.
                raise RuntimeError(
                    f"{operation} failed with status {resp.status_code}"
                )
            return resp

        status = last_response.status_code if last_response else 401
        raise RuntimeError(f"{operation} failed with status {status}")

    def _get_authenticated(self, url: str, operation: str) -> requests.Response:
        return self._request_authenticated(
            lambda token: self._auth.session.get(
                url, headers=self._api_headers(token), timeout=30
            ),
            operation,
        )

    def _post_authenticated(
        self, url: str, payload: dict, operation: str
    ) -> requests.Response:
        return self._request_authenticated(
            lambda token: self._auth.session.post(
                url, json=payload, headers=self._api_headers(token), timeout=30
            ),
            operation,
        )

    def meterList(self) -> PpgList:
        resp = self._get_authenticated(devices_list_url, "Meter list")
        return ppg_list_from_dict(_json(resp, "Meter list"))

    def readingForMeter(self, meter_id) -> PpgReadingForMeter:
        # meter_id comes from the meter list response; encode it so an odd or
        # compromised value cannot append extra query parameters.
        resp = self._get_authenticated(
            readings_url + quote(str(meter_id), safe=""), "Reading"
        )
        return ppg_reading_for_meter_from_dict(_json(resp, "Reading"))

    def invoices(self) -> Invoices:
        resp = self._get_authenticated(invoices_url, "Invoices")
        return invoices_from_dict(_json(resp, "Invoices"))

    def addReading(
        self,
        meter_id: str,
        value: float,
        reading_date: date | None = None,
        consent_meter_reset: bool = False,
    ) -> ReadingResult:
        """Submit a meter reading to Orlen EBOK.

        This is a billable write: Orlen invoices from the value submitted, so
        callers are responsible for having checked it. Nothing here can tell a
        mistyped reading from a real one - the only server-side guards are the
        reporting window and a value lower than the previous one (code 1040).
        """
        submission = ReadingSubmission(
            meter_id=meter_id,
            value=value,
            reading_date=reading_date or date.today(),
            consent_meter_reset=consent_meter_reset,
        )
        _LOGGER.debug("Submitting reading %s for meter %s", value, meter_id)
        resp = self._post_authenticated(
            add_reading_url, submission.to_payload(), "Add reading"
        )
        data = _json(resp, "Add reading")
        code = data.get("Code")
        if code != 0:
            message = error_message(code)
            _LOGGER.error(
                "Orlen EBOK rejected reading %s for meter %s (code %s): %s",
                value,
                meter_id,
                code,
                message,
            )
            raise ReadingRejectedError(code, message)
        result = ReadingResult.from_dict(data)
        _LOGGER.info(
            "Reading %s accepted for meter %s (cancellable: %s)",
            result.value,
            result.meter_id or meter_id,
            result.can_be_cancelled,
        )
        return result

    def login(self, *, allow_interactive: bool = False) -> str:
        with self._login_lock:
            _LOGGER.debug(
                "PgnigApi.login() delegating to %s", type(self._auth).__name__
            )
            if self._auth_method == AUTH_METHOD_ORLEN_ID and isinstance(
                self._auth, OrlenIDAuth
            ):
                return self._auth.login(allow_interactive=allow_interactive)
            return self._auth.login()

    def export_orlen_session(self) -> dict | None:
        if self._auth_method != AUTH_METHOD_ORLEN_ID or not isinstance(
            self._auth, OrlenIDAuth
        ):
            return None
        return self._auth.export_session()

    def complete_mfa(self, pending: dict, code: str) -> str:
        if self._auth_method != AUTH_METHOD_ORLEN_ID:
            raise ValueError("MFA is only supported for OrlenID authentication")
        if not isinstance(self._auth, OrlenIDAuth):
            raise ValueError("OrlenID auth handler is not active")
        return self._auth.complete_mfa(pending, code)
