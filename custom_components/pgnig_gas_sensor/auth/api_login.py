"""Legacy API login strategy for Orlen EBOK."""
import logging

import requests

from . import AuthMethod, AuthMethodInfo, AuthRegistry, new_device_id

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://ebok.myorlen.pl"
login_url = f"{BASE_URL}/auth/login-v3?api-version=3.0"

browser_headers = {
    'Accept': 'application/json',
    'Accept-Language': 'pl-PL,pl;q=0.9,en-US;q=0.8,en;q=0.7',
    'Cache-Control': 'no-cache',
    'Content-Type': 'application/json',
    'Origin': BASE_URL,
    'Pragma': 'no-cache',
    'Referer': f'{BASE_URL}/',
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36',
    'sec-ch-ua': '"Chromium";v="148", "Google Chrome";v="148", "Not/A)Brand";v="99"',
    'sec-ch-ua-mobile': '?0',
    'sec-ch-ua-platform': '"macOS"',
    'Sec-Fetch-Dest': 'empty',
    'Sec-Fetch-Mode': 'cors',
    'Sec-Fetch-Site': 'same-origin',
}


@AuthRegistry.register
class ApiLoginAuth(AuthMethod):
    def __init__(self, username, password, device_id=None) -> None:
        self.username = username
        self.password = password
        # Random and persisted with the config entry - never derived from the
        # username, or the token Orlen trusts to skip MFA would be recomputable.
        self._device_id = device_id or new_device_id()
        self._session = requests.Session()
        self._session.headers.update(browser_headers)
        self._session.cookies.set("pgnig-ebok-device-token", self._device_id)
        self._cached_token: str = ""

    @property
    def session(self) -> requests.Session:
        return self._session

    @property
    def info(self) -> AuthMethodInfo:
        return AuthMethodInfo(
            id="api_login",
            name="API Login (legacy)",
            description="Legacy username/password login via API"
        )

    def _init_session(self):
        _LOGGER.debug("Initializing session with GET %s", BASE_URL)
        resp = self._session.get(BASE_URL, timeout=30)
        # The cookie jar holds session material, so it stays out of the logs.
        _LOGGER.debug("Session init status: %s", resp.status_code)

    def invalidate_token(self) -> None:
        """Drop in-memory API token so the next login() fetches a fresh one."""
        _LOGGER.debug("Invalidating cached auth token")
        self._cached_token = ""

    def login(self) -> str:
        if self._cached_token:
            _LOGGER.debug("Using cached auth token")
            return self._cached_token

        _LOGGER.debug("Starting API login for user %s", self.username)
        self._init_session()

        payload = {"identificator": self.username,
                   "accessPin": self.password,
                   "rememberLogin": False,
                   "DeviceId": self._device_id,
                   "DeviceName": "Home Assistant",
                   "DeviceType": "Web"}
        # Login responses carry the API token, so neither the body nor the
        # response headers ever reach the logs or the exception message.
        _LOGGER.debug("Posting to %s", login_url)
        response = self._session.post(login_url, json=payload, timeout=30)
        _LOGGER.debug("Login response status: %s", response.status_code)
        if not response.ok:
            _LOGGER.error("Login HTTP %s", response.status_code)
            raise RuntimeError(f"Login failed with status {response.status_code}")
        try:
            data = response.json()
        except ValueError as e:
            _LOGGER.error("Non-JSON login response (status %s)", response.status_code)
            raise RuntimeError(
                f"Login returned non-JSON response (status {response.status_code})"
            ) from e
        token = data.get('Token')
        if not token:
            _LOGGER.error("Login response missing Token field")
            raise RuntimeError("Login response missing 'Token' field")
        self._cached_token = token
        _LOGGER.debug("Token obtained")
        return token
