"""OrlenID OID login strategy for Orlen EBOK."""
from __future__ import annotations

import logging
import re
from html import unescape
from typing import Any
from urllib.parse import quote, urljoin

import requests
from urllib3.exceptions import LocationParseError
from urllib3.util import parse_url

from . import AuthMethod, AuthMethodInfo, AuthRegistry, new_device_id
from .exceptions import (
    InvalidAuthError,
    MfaFailedError,
    MfaRequired,
    MfaSessionExpiredError,
    SessionExpiredError,
)

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://ebok.myorlen.pl"

browser_headers = {
    "Accept-Language": "pl-PL,pl;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
    "Content-Type": "application/json",
    "Origin": BASE_URL,
    "Pragma": "no-cache",
    "Referer": f"{BASE_URL}/",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36"
    ),
    "sec-ch-ua": '"Chromium";v="148", "Google Chrome";v="148", "Not/A)Brand";v="99"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"macOS"',
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
}

FORM_URLENCODED_HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# netzbegruenung SMS authenticator uses name="code"; login-otp.ftl uses "otp"/"totp".
MFA_FIELD_CANDIDATES = ("code", "otp", "totp", "smsCode", "mfa_code", "verificationCode")

LOGIN_FORM_FIELD_NAMES = {"username", "password", "credentialId"}

# Redirect URLs and form actions arrive from HTTP responses. Before they are
# followed - and above all before credentials are posted to one - the host has
# to belong to Orlen, or a compromised or misconfigured endpoint could steer
# the login flow at an attacker's server.
_TRUSTED_HOST_SUFFIXES = ("orlen.pl", "myorlen.pl")


def _is_trusted_url(url: str) -> bool:
    """Whether a URL leads to Orlen over an encrypted connection.

    Parsed with urllib3 because that is what requests connects with. urlparse
    reads some URLs differently: it takes `https://evil.example\\@orlen.pl` for
    orlen.pl, while the request goes to evil.example.
    """
    try:
        parsed = parse_url(url)
    except LocationParseError:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.host or "").lower()
    return any(
        host == suffix or host.endswith("." + suffix)
        for suffix in _TRUSTED_HOST_SUFFIXES
    )


def _loggable(url: str) -> str:
    """A URL without its query, which carries one-time codes and session state."""
    return str(url).split("?", 1)[0]


def _iter_forms(html: str, base_url: str) -> list[tuple[str, dict[str, str]]]:
    forms: list[tuple[str, dict[str, str]]] = []
    for form_match in re.finditer(
        r"<form\b[^>]*action=\"([^\"]+)\"[^>]*>(.*?)</form>",
        html,
        re.IGNORECASE | re.DOTALL,
    ):
        action = unescape(form_match.group(1).replace("&amp;", "&"))
        if action.startswith("/"):
            action = urljoin(base_url, action)
        fields: dict[str, str] = {}
        for input_match in re.finditer(
            r"<input[^>]+name=\"([^\"]+)\"[^>]*>",
            form_match.group(2),
            re.IGNORECASE,
        ):
            tag = input_match.group(0)
            name = input_match.group(1)
            value_match = re.search(r'value="([^"]*)"', tag, re.IGNORECASE)
            input_type = re.search(r'type="([^"]+)"', tag, re.IGNORECASE)
            if input_type and input_type.group(1).lower() in {"submit", "button", "image"}:
                if name:
                    fields[name] = value_match.group(1) if value_match else ""
                continue
            fields[name] = unescape(value_match.group(1) if value_match else "")
        forms.append((action, fields))
    return forms


def _extract_form(html: str, base_url: str) -> tuple[str, dict[str, str]]:
    forms = _iter_forms(html, base_url)
    return forms[0] if forms else ("", {})


def _find_mfa_form(html: str, base_url: str) -> tuple[str, dict[str, str], str]:
    """Return MFA form action, hidden fields, and OTP field name."""
    for action, fields in _iter_forms(html, base_url):
        field_name = _detect_mfa_field(html, fields)
        if not field_name:
            continue
        mfa_fields = {
            k: v
            for k, v in fields.items()
            if k not in LOGIN_FORM_FIELD_NAMES and k != field_name
        }
        return action, mfa_fields, field_name
    return "", {}, ""


def _detect_mfa_field(html: str, fields: dict[str, str]) -> str | None:
    lowered = html.lower()
    if not any(
        token in lowered
        for token in ("otp", "totp", "sms", "kod", "weryfik", "uwierzyteln", "mfa", "jednoraz")
    ):
        return None

    for candidate in MFA_FIELD_CANDIDATES:
        if candidate in fields:
            return candidate
        if re.search(rf'name=["\']{candidate}["\']', html, re.IGNORECASE):
            return candidate
    return None


def _is_keycloak_url(url: str) -> bool:
    lowered = url.lower()
    return any(
        token in lowered
        for token in ("login-actions", "openid-connect", "orlenid", "keycloak", "/auth/realms/")
    )


def _looks_like_mfa_challenge(response: requests.Response) -> bool:
    if f"{BASE_URL}/home" in response.url:
        return False
    _, _, field_name = _find_mfa_form(response.text, response.url)
    return bool(field_name)


def _normalize_otp_code(code: str) -> str:
    return re.sub(r"\D", "", (code or "").strip())


def _cookies_for_storage(jar: requests.cookies.RequestsCookieJar) -> list[dict[str, str]]:
    """Serialize session cookies with domain/path for MFA step restore."""
    cookies: list[dict[str, str]] = []
    internal = getattr(jar, "_cookies", None)
    if internal:
        for domain, paths in internal.items():
            for path, names in paths.items():
                for cookie in names.values():
                    cookies.append(
                        {
                            "name": cookie.name,
                            "value": cookie.value,
                            "domain": cookie.domain or domain or "",
                            "path": cookie.path or path or "/",
                        }
                    )
        return cookies

    for name, value in jar.get_dict().items():
        cookies.append(
            {"name": name, "value": value, "domain": "", "path": "/"}
        )
    return cookies


def _restore_cookies(session: requests.Session, cookies: list[dict[str, str]]) -> None:
    session.cookies.clear()
    for cookie in cookies:
        set_kwargs: dict[str, str] = {"path": cookie.get("path") or "/"}
        domain = (cookie.get("domain") or "").strip()
        if domain:
            set_kwargs["domain"] = domain
        session.cookies.set(
            cookie["name"],
            cookie["value"],
            **set_kwargs,
        )


def _is_login_page(html: str) -> bool:
    for _, fields in _iter_forms(html, ""):
        if "username" in fields and "password" in fields:
            return _detect_mfa_field(html, fields) is None
    return False


def _build_mfa_payload(
    form_fields: dict[str, str],
    field_name: str,
    otp_code: str,
) -> dict[str, str]:
    """Build POST body for MFA form without polluting SMS forms with login fields."""
    payload = dict(form_fields)
    payload[field_name] = otp_code
    # Standard Keycloak OTP/TOTP forms use a submit input named "login".
    if field_name in {"otp", "totp"} and "login" not in payload:
        payload["login"] = "Log In"
    return payload


@AuthRegistry.register
class OrlenIDAuth(AuthMethod):
    def __init__(
        self,
        username: str,
        password: str,
        session_data: dict[str, Any] | None = None,
        mfa_enabled: bool = True,
        device_id: str | None = None,
    ) -> None:
        self.username = username
        self.password = password
        # A stored session wins: it carries the device Orlen has already seen
        # and trusted. Otherwise use the id persisted with the config entry,
        # or a fresh random one (never derived from the username).
        self._device_id = device_id or new_device_id()
        self._session = requests.Session()
        self._session.headers.update(browser_headers)
        self._cached_token: str = ""
        self._mfa_enabled = mfa_enabled
        if session_data:
            stored_device_id = session_data.get("device_id")
            if stored_device_id:
                self._device_id = stored_device_id
            cookies = session_data.get("cookies", [])
            if isinstance(cookies, dict):
                # The dict shape carries no domain or path per cookie; treat it
                # like the empty-domain fallback of the list shape.
                cookies = [
                    {"name": name, "value": value, "domain": "", "path": "/"}
                    for name, value in cookies.items()
                ]
            if cookies:
                _restore_cookies(self._session, cookies)
            # Persisted token is not restored — it expires independently of OIDC cookies.
        self._session.cookies.set("pgnig-ebok-device-token", self._device_id)

    @property
    def session(self) -> requests.Session:
        return self._session

    @property
    def info(self) -> AuthMethodInfo:
        return AuthMethodInfo(
            id="orlen_id",
            name="OrlenID",
            description="OrlenID OID login",
        )

    def _reset_session_cookies(self) -> None:
        """Drop stale auth cookies before a credential login, keep the device.

        A restored session that could not be refreshed still holds expired
        Keycloak cookies. Carrying them into a fresh login makes Keycloak land
        on an unexpected page, which this flow can only report as a bogus
        "credentials rejected". The device token is put back so Orlen still
        recognises the device and need not send another SMS code.
        """
        self._session.cookies.clear()
        self._session.cookies.set("pgnig-ebok-device-token", self._device_id)

    def _init_session(self) -> None:
        _LOGGER.debug("Initializing session with GET %s", BASE_URL)
        resp = self._session.get(BASE_URL, timeout=30)
        _LOGGER.debug("Session init status: %s", resp.status_code)

    def _fetch_auth_token(self) -> str:
        auth_token_url = (
            f"{BASE_URL}/auth/get-auth-token-v2?deviceId={quote(self._device_id, safe='')}"
            f"&api-version=3.0"
        )
        res_auth = self._session.get(
            auth_token_url,
            headers={
                "Accept": "application/json, text/plain, */*",
                "Referer": f"{BASE_URL}/home",
            },
            timeout=30,
        )
        _LOGGER.debug("Auth token response: status=%s", res_auth.status_code)
        if res_auth.status_code != 200:
            raise RuntimeError(
                f"Auth token request failed with status {res_auth.status_code}"
            )
        try:
            token = res_auth.json().get("Token", "")
        except ValueError as err:
            # EBOK answers unknown paths with its HTML landing page and status 200.
            raise RuntimeError("Auth token response is not JSON") from err
        if not token:
            raise RuntimeError("Auth token response missing Token field")
        self._cached_token = token
        return token

    def _complete_oidc_session(self, response: requests.Response) -> str:
        """Finish OIDC login after password or MFA and fetch EBOK API token."""
        if _looks_like_mfa_challenge(response):
            raise MfaFailedError("Invalid or expired MFA code")

        if _is_keycloak_url(response.url):
            if _is_login_page(response.text):
                raise MfaSessionExpiredError(
                    "MFA session expired — log in again with username and password, "
                    "then enter the latest SMS code."
                )
            raise MfaFailedError(
                "Authentication did not complete; still on OrlenID login page"
            )

        if f"{BASE_URL}/home" not in response.url:
            _LOGGER.info(
                "OrlenID post-auth URL is %s; navigating to /home before token fetch",
                _loggable(response.url),
            )
            response = self._session.get(
                f"{BASE_URL}/home",
                headers={"Referer": response.url},
                timeout=30,
                allow_redirects=True,
            )

        if _looks_like_mfa_challenge(response):
            raise MfaFailedError("Invalid or expired MFA code")

        if _is_keycloak_url(response.url):
            raise MfaFailedError(
                "Authentication did not complete; OrlenID redirected back to login"
            )

        return self._fetch_auth_token()

    def _build_pending_mfa(self, response: requests.Response) -> dict[str, Any]:
        action, fields, mfa_field = _find_mfa_form(response.text, response.url)
        if not action or not mfa_field:
            raise InvalidAuthError(
                "OrlenID rejected credentials or returned an unexpected login page"
            )
        _LOGGER.info(
            "OrlenID MFA required; post_url=%s field=%s hidden_fields=%s",
            _loggable(action),
            mfa_field,
            list(fields.keys()),
        )
        return {
            "username": self.username,
            "password": self.password,
            "device_id": self._device_id,
            "cookies": _cookies_for_storage(self._session.cookies),
            "mfa_post_url": action,
            "mfa_form_fields": fields,
            "mfa_field_name": mfa_field,
            "mfa_referer": response.url,
            "mfa_enabled": self._mfa_enabled,
        }

    @classmethod
    def from_pending(cls, pending: dict[str, Any]) -> OrlenIDAuth:
        auth = cls.__new__(cls)
        auth.username = pending["username"]
        auth.password = pending.get("password", "")
        auth._device_id = pending["device_id"]
        auth._cached_token = ""
        auth._session = requests.Session()
        auth._session.headers.update(browser_headers)
        cookies = pending.get("cookies", [])
        if isinstance(cookies, dict):
            cookies = [
                {"name": name, "value": value, "domain": "", "path": "/"}
                for name, value in cookies.items()
            ]
        if cookies:
            _restore_cookies(auth._session, cookies)
        auth._session.cookies.set("pgnig-ebok-device-token", auth._device_id)
        auth._mfa_enabled = pending.get("mfa_enabled", True)
        return auth

    def complete_mfa(self, pending: dict[str, Any], code: str) -> str:
        """Submit SMS / OTP code and finish OrlenID login."""
        auth = self.from_pending(pending)
        post_url = pending["mfa_post_url"]
        field_name = pending["mfa_field_name"]
        if not _is_trusted_url(post_url):
            raise InvalidAuthError(
                "OrlenID MFA form action is not a trusted Orlen URL"
            )
        otp_code = _normalize_otp_code(code)
        if not otp_code:
            raise MfaFailedError("MFA code is empty")

        payload = _build_mfa_payload(
            pending.get("mfa_form_fields", {}),
            field_name,
            otp_code,
        )

        _LOGGER.info(
            "Submitting OrlenID MFA to %s using field %s payload_keys=%s",
            _loggable(post_url),
            field_name,
            sorted(payload.keys()),
        )
        response = auth._session.post(
            post_url,
            data=payload,
            headers={
                **FORM_URLENCODED_HEADERS,
                "Referer": pending.get("mfa_referer", post_url),
                "Origin": urljoin(post_url, "/"),
            },
            timeout=30,
            allow_redirects=True,
        )
        _LOGGER.info(
            "OrlenID MFA response: final_url=%s status=%s",
            _loggable(response.url),
            response.status_code,
        )

        if _looks_like_mfa_challenge(response):
            refreshed = auth._build_pending_mfa(response)
            pending.update(refreshed)
            raise MfaFailedError(
                "Invalid MFA code — enter the latest SMS code without spaces."
            )

        try:
            token = auth._complete_oidc_session(response)
        except MfaSessionExpiredError:
            _LOGGER.warning(
                "OrlenID MFA session expired; user must restart login with password"
            )
            raise
        except MfaFailedError:
            _LOGGER.warning(
                "OrlenID MFA failed: final_url=%s status=%s",
                _loggable(response.url),
                response.status_code,
            )
            raise

        self._session = auth._session
        self._cached_token = token
        self._device_id = auth._device_id
        return token

    def export_session(self) -> dict[str, Any]:
        return {
            "device_id": self._device_id,
            "cookies": _cookies_for_storage(self._session.cookies),
            "token": self._cached_token,
        }

    def _try_restore_session_token(self) -> str | None:
        if not list(self._session.cookies.keys()):
            return None
        try:
            return self._fetch_auth_token()
        except RuntimeError:
            _LOGGER.debug("Stored OrlenID session invalid, attempting silent SSO refresh...")
            try:
                init_url = f"{BASE_URL}/auth/oid/init-login?api-version=3.0"
                init_data = {
                    "DeviceId": self._device_id,
                    "DeviceType": "Web",
                    "DeviceName": "HomeAssistant wersja: 0.1",
                    "LightweightRedirectUrl": f"{BASE_URL}/?show=modal",
                    "FinalizeRegistrationRedirectUrl": f"{BASE_URL}/aktywuj-oid/",
                }
                resp_init = self._session.post(init_url, json=init_data, timeout=30)
                if resp_init.ok and "RedirectUrl" in resp_init.json():
                    redirect_url = resp_init.json()["RedirectUrl"]
                    if not _is_trusted_url(redirect_url):
                        _LOGGER.warning(
                            "Silent SSO refresh pointed at an untrusted host; refusing"
                        )
                        self._cached_token = ""
                        return None
                    resp_sso = self._session.get(redirect_url, timeout=30, allow_redirects=True)
                    if f"{BASE_URL}/home" in resp_sso.url:
                        _LOGGER.debug("Silent SSO refresh successful")
                        return self._fetch_auth_token()
            except Exception as e:
                _LOGGER.debug("Silent SSO refresh failed: %s", type(e).__name__)
                
            self._cached_token = ""
            return None

    def invalidate_token(self) -> None:
        """Drop in-memory API token so the next login() fetches a fresh one."""
        _LOGGER.debug("Invalidating cached auth token")
        self._cached_token = ""

    def login(self, *, allow_interactive: bool = False) -> str:
        if self._cached_token:
            _LOGGER.debug("Using cached auth token")
            return self._cached_token

        restored = self._try_restore_session_token()
        if restored:
            return restored

        if not allow_interactive and self._mfa_enabled:
            raise SessionExpiredError(
                "OrlenID session expired; re-authenticate in Home Assistant"
            )

        _LOGGER.debug("Starting OrlenID login flow")
        self._reset_session_cookies()
        self._init_session()

        init_url = f"{BASE_URL}/auth/oid/init-login?api-version=3.0"
        init_data = {
            "DeviceId": self._device_id,
            "DeviceType": "Web",
            "DeviceName": "HomeAssistant wersja: 0.1",
            "LightweightRedirectUrl": f"{BASE_URL}/?show=modal",
            "FinalizeRegistrationRedirectUrl": f"{BASE_URL}/aktywuj-oid/",
        }

        response_init = self._session.post(init_url, json=init_data, timeout=30)
        _LOGGER.debug("Init login response: status=%s", response_init.status_code)
        if not response_init.ok:
            raise RuntimeError(
                f"OrlenID init-login failed with status {response_init.status_code}"
            )

        redirect_url = response_init.json().get("RedirectUrl")
        if not redirect_url:
            raise RuntimeError("OrlenID init-login response missing RedirectUrl")
        if not _is_trusted_url(redirect_url):
            raise RuntimeError(
                "OrlenID init-login returned an untrusted redirect URL"
            )

        response_page = self._session.get(redirect_url, timeout=30)
        match = re.search(r'action="([^"]+)"', response_page.text)
        _LOGGER.debug(
            "Login page fetched: status=%s, form action found=%s",
            response_page.status_code,
            match is not None,
        )
        if not match:
            raise RuntimeError("OrlenID login form not found on SSO page")

        post_url = match.group(1).replace("&amp;", "&")
        if not _is_trusted_url(post_url):
            raise RuntimeError(
                "OrlenID login form action is not a trusted Orlen URL"
            )
        _LOGGER.debug("Posting credentials to %s", _loggable(post_url))
        final_response = self._session.post(
            post_url,
            data={
                "username": self.username,
                "password": self.password,
                "credentialId": "",
            },
            headers={
                **FORM_URLENCODED_HEADERS,
                "Referer": redirect_url,
                "Origin": urljoin(post_url, "/"),
            },
            timeout=30,
            allow_redirects=True,
        )
        _LOGGER.debug(
            "Credentials posted: final_url=%s, status=%s",
            _loggable(final_response.url),
            final_response.status_code,
        )

        if "CANCEL_2FA" in final_response.text:
            _LOGGER.debug("Found 2FA enrollment screen, attempting to skip...")
            match = re.search(r'action="([^"]+)"', final_response.text)
            if match:
                action_url = match.group(1).replace("&amp;", "&")
                if not _is_trusted_url(action_url):
                    raise RuntimeError(
                        "OrlenID 2FA enrollment form action is not a trusted Orlen URL"
                    )
                final_response = self._session.post(
                    action_url,
                    data={"CANCEL_2FA": "Pomiń"},
                    headers={
                        **FORM_URLENCODED_HEADERS,
                        "Referer": final_response.url,
                        "Origin": urljoin(action_url, "/"),
                    },
                    timeout=30,
                    allow_redirects=True,
                )
                _LOGGER.debug(
                    "Skipped 2FA enrollment: final_url=%s, status=%s",
                    _loggable(final_response.url),
                    final_response.status_code,
                )

        if _looks_like_mfa_challenge(final_response):
            raise MfaRequired(self._build_pending_mfa(final_response))

        if f"{BASE_URL}/home" in final_response.url:
            return self._fetch_auth_token()

        if not _is_keycloak_url(final_response.url):
            try:
                return self._complete_oidc_session(final_response)
            except MfaFailedError:
                pass

        raise InvalidAuthError(
            "OrlenID rejected credentials — username or password is incorrect"
        )
