"""Tests for OrlenIDAuth auth method with mocked HTTP."""
from unittest.mock import MagicMock, patch

import pytest
import requests

from custom_components.pgnig_gas_sensor.auth import AuthRegistry
from custom_components.pgnig_gas_sensor.auth.orlen_id import _is_trusted_url
from custom_components.pgnig_gas_sensor.auth.exceptions import (
    InvalidAuthError,
    MfaFailedError,
    SessionExpiredError,
)


def _mock_resp(json_data=None, status_code=200, text=""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.text = text
    if json_data is not None:
        resp.json.return_value = json_data
    resp.headers = {}
    return resp


@pytest.fixture
def auth():
    cls = AuthRegistry.get("orlen_id")
    return cls("oid_user@test.pl", "oid_pass")


def test_init_sets_session_and_cookies(auth):
    assert auth._session is not None
    assert isinstance(auth._session, requests.Session)
    assert auth._session.headers.get("User-Agent") is not None
    assert auth._session.cookies.get("pgnig-ebok-device-token")
    assert auth._cached_token == ""


def test_session_property(auth):
    assert auth.session is auth._session


def test_info(auth):
    info = auth.info
    assert info.id == "orlen_id"
    assert info.name == "OrlenID"


def test_login_returns_cached_token(auth):
    auth._cached_token = "cached-oid-token"
    with patch.object(auth, "_init_session") as mock_init:
        token = auth.login(allow_interactive=True)
        assert token == "cached-oid-token"
        mock_init.assert_not_called()


def test_login_full_flow_success(auth):
    with patch.object(auth, "_session") as mock_session, patch.object(
        auth, "_try_restore_session_token", return_value=None
    ):
        auth._device_id = "mocked-device-id"
        mock_token_resp = _mock_resp({"Token": "oid-token-xyz"}, status_code=200)
        cred_resp = _mock_resp(status_code=200)
        cred_resp.url = "https://ebok.myorlen.pl/home"
        mock_session.post.side_effect = [
            _mock_resp({"RedirectUrl": "https://oid.orlen.pl/auth"}, status_code=200),
            cred_resp,
        ]
        mock_session.get.side_effect = [
            _mock_resp(status_code=200),
            _mock_resp(text='<form action="https://oid.orlen.pl/auth">'),
            mock_token_resp,
        ]
        token = auth.login(allow_interactive=True)
        assert token == "oid-token-xyz"
        assert auth._cached_token == "oid-token-xyz"


def test_login_raises_when_login_form_missing(auth):
    with patch.object(auth, "_session") as mock_session, patch.object(
        auth, "_try_restore_session_token", return_value=None
    ):
        mock_session.post.return_value = _mock_resp(
            {"RedirectUrl": "https://oid.orlen.pl/auth"}, status_code=200
        )
        mock_session.get.side_effect = [
            _mock_resp(status_code=200),
            _mock_resp(text="<html>No form here</html>"),
        ]
        with pytest.raises(RuntimeError, match="login form not found"):
            auth.login(allow_interactive=True)


def test_login_raises_invalid_auth_when_not_redirected_to_home(auth):
    with patch.object(auth, "_session") as mock_session, patch.object(
        auth, "_try_restore_session_token", return_value=None
    ):
        cred_resp = _mock_resp(status_code=200)
        cred_resp.url = "https://oid-ws.orlen.pl/login-actions/authenticate"
        mock_session.post.side_effect = [
            _mock_resp({"RedirectUrl": "https://oid.orlen.pl/auth"}, status_code=200),
            cred_resp,
        ]
        mock_session.get.side_effect = [
            _mock_resp(status_code=200),
            _mock_resp(text='<form action="https://oid.orlen.pl/auth">'),
        ]
        with pytest.raises(InvalidAuthError):
            auth.login(allow_interactive=True)


def test_login_raises_when_auth_token_request_fails(auth):
    with patch.object(auth, "_session") as mock_session, patch.object(
        auth, "_try_restore_session_token", return_value=None
    ):
        cred_resp = _mock_resp(status_code=200)
        cred_resp.url = "https://ebok.myorlen.pl/home"
        mock_session.post.side_effect = [
            _mock_resp({"RedirectUrl": "https://oid.orlen.pl/auth"}, status_code=200),
            cred_resp,
        ]
        mock_session.get.side_effect = [
            _mock_resp(status_code=200),
            _mock_resp(text='<form action="https://oid.orlen.pl/auth">'),
            _mock_resp(status_code=401, text="unauthorized"),
        ]
        with pytest.raises(RuntimeError, match="Auth token"):
            auth.login(allow_interactive=True)


def test_session_data_restores_cookies_not_token():
    cls = AuthRegistry.get("orlen_id")
    auth = cls(
        "oid_user@test.pl",
        "oid_pass",
        session_data={
            "device_id": "stored-device",
            "cookies": [
                {
                    "name": "session",
                    "value": "abc",
                    "domain": "ebok.myorlen.pl",
                    "path": "/",
                }
            ],
            "token": "expired-stale-token",
        },
    )
    assert auth._cached_token == ""
    assert auth._device_id == "stored-device"
    with patch.object(auth, "_fetch_auth_token", return_value="fresh-token") as mock_fetch:
        token = auth.login(allow_interactive=True)
        assert token == "fresh-token"
        mock_fetch.assert_called_once()


def test_login_refuses_untrusted_redirect_url(auth):
    """A redirect to a host Orlen does not control must never be followed."""
    with patch.object(auth, "_session") as mock_session, patch.object(
        auth, "_try_restore_session_token", return_value=None
    ):
        mock_session.post.return_value = _mock_resp(
            {"RedirectUrl": "https://evil.example.com/auth"}, status_code=200
        )
        with pytest.raises(RuntimeError, match="untrusted redirect"):
            auth.login(allow_interactive=True)
        # Credentials must not be posted anywhere after the refusal.
        assert mock_session.post.call_count == 1


@pytest.mark.parametrize(
    "url", ["https://oid-ws.orlen.pl/auth?x=1", "https://ebok.myorlen.pl/home"]
)
def test_orlen_urls_are_trusted(url):
    assert _is_trusted_url(url)


@pytest.mark.parametrize(
    "url",
    [
        # requests reads a backslash as the end of the host, urlparse does not.
        "https://evil.example\\@orlen.pl/auth",
        "https://evil.example\\.orlen.pl/auth",
        "https://orlen.pl@evil.example/auth",
        "https://orlen.pl.evil.example/auth",
        "https://evilorlen.pl/auth",
        "http://oid-ws.orlen.pl/auth",
        "https://[broken/auth",
        "/auth",
        "",
    ],
)
def test_other_urls_are_not_trusted(url):
    assert not _is_trusted_url(url)


@pytest.mark.parametrize(
    "action",
    [
        "https://evil.example/auth",
        "https://evil.example\\@orlen.pl/auth",
        "http://oid-ws.orlen.pl/auth",
    ],
)
def test_password_is_not_posted_to_an_untrusted_form(auth, action):
    with patch.object(auth, "_session") as mock_session, patch.object(
        auth, "_try_restore_session_token", return_value=None
    ):
        mock_session.post.return_value = _mock_resp(
            {"RedirectUrl": "https://oid-ws.orlen.pl/auth"}, status_code=200
        )
        mock_session.get.return_value = _mock_resp(text=f'<form action="{action}">')
        with pytest.raises(RuntimeError, match="not a trusted Orlen URL"):
            auth.login(allow_interactive=True)
    # Only init-login was called; the form with the password never was.
    assert mock_session.post.call_count == 1


def test_complete_mfa_refuses_untrusted_post_url():
    cls = AuthRegistry.get("orlen_id")
    auth = cls("oid_user@test.pl", "oid_pass")
    pending = {
        "username": "oid_user@test.pl",
        "password": "oid_pass",
        "device_id": "dev",
        "cookies": [],
        "mfa_post_url": "https://evil.example.com/auth",
        "mfa_form_fields": {},
        "mfa_field_name": "code",
    }
    with pytest.raises(InvalidAuthError, match="not a trusted Orlen URL"):
        auth.complete_mfa(pending, "123456")


def test_login_without_interactive_raises_when_session_expired(auth):
    with patch.object(auth, "_try_restore_session_token", return_value=None):
        with pytest.raises(SessionExpiredError):
            auth.login()


def test_invalidate_token_clears_cache(auth):
    auth._cached_token = "cached"
    auth.invalidate_token()
    assert auth._cached_token == ""


def test_login_non_interactive_mfa_enabled_blocks(auth):
    auth._mfa_enabled = True
    with patch.object(auth, "_try_restore_session_token", return_value=None):
        with pytest.raises(SessionExpiredError, match="re-authenticate"):
            auth.login(allow_interactive=False)


def test_login_non_interactive_mfa_disabled_proceeds(auth):
    auth._mfa_enabled = False
    with patch.object(auth, "_try_restore_session_token", return_value=None):
        with patch.object(auth, "_init_session") as mock_init:
            # It should proceed to initialize session and try to login
            with pytest.raises(RuntimeError):  # It will fail later in the flow due to no mock setup
                auth.login(allow_interactive=False)
            mock_init.assert_called_once()


def test_try_restore_session_token_silent_sso_success(auth):
    auth._session.cookies.set("dummy", "val")
    with patch.object(auth, "_fetch_auth_token", side_effect=[RuntimeError("Expired"), "fresh-token-sso"]):
        with patch.object(auth, "_session") as mock_session:
            mock_session.cookies.keys.return_value = ["dummy"]
            
            init_resp = _mock_resp({"RedirectUrl": "https://sso.orlen.pl/redirect"}, status_code=200)
            sso_resp = _mock_resp(status_code=200)
            sso_resp.url = "https://ebok.myorlen.pl/home"
            
            mock_session.post.return_value = init_resp
            mock_session.get.return_value = sso_resp
            
            token = auth._try_restore_session_token()
            assert token == "fresh-token-sso"
            assert mock_session.post.called
            assert mock_session.get.called


def test_try_restore_session_token_silent_sso_failure(auth):
    auth._session.cookies.set("dummy", "val")
    with patch.object(auth, "_fetch_auth_token", side_effect=RuntimeError("Expired")):
        with patch.object(auth, "_session") as mock_session:
            mock_session.cookies.keys.return_value = ["dummy"]
            
            init_resp = _mock_resp({"RedirectUrl": "https://sso.orlen.pl/redirect"}, status_code=200)
            sso_resp = _mock_resp(status_code=200)
            sso_resp.url = "https://ebok.myorlen.pl/login"  # Not home, so failed
            
            mock_session.post.return_value = init_resp
            mock_session.get.return_value = sso_resp
            
            token = auth._try_restore_session_token()
            assert token is None
            assert auth._cached_token == ""



DEVICE_COOKIE = "pgnig-ebok-device-token"


def _device_cookie(auth) -> str:
    return auth.session.cookies.get(DEVICE_COOKIE)


def test_logins_without_a_stored_session_get_fresh_random_devices():
    """The device token must not be recomputable from the username, so two
    installs without a stored session never present the same device. Stability
    across restarts comes from the stored session, not from derivation.
    """
    OrlenIDAuth = AuthRegistry.get("orlen_id")
    first = OrlenIDAuth("user@example.pl", "pw")
    second = OrlenIDAuth("user@example.pl", "pw")

    assert _device_cookie(first) != _device_cookie(second)


def test_explicit_device_id_is_used():
    """The id persisted with the config entry is what a fresh login presents."""
    OrlenIDAuth = AuthRegistry.get("orlen_id")
    auth = OrlenIDAuth("user@example.pl", "pw", device_id="entry-device-id")

    assert _device_cookie(auth) == "entry-device-id"


def test_session_data_dict_cookies_are_restored():
    """Sessions stored as a plain name-to-value mapping are accepted too."""
    cls = AuthRegistry.get("orlen_id")
    auth = cls(
        "oid_user@test.pl",
        "oid_pass",
        session_data={
            "device_id": "stored-device",
            "cookies": {"KEYCLOAK_SESSION": "abc"},
        },
    )

    assert auth.session.cookies.get("KEYCLOAK_SESSION") == "abc"
    assert auth._device_id == "stored-device"


def test_stored_device_id_still_wins():
    """Existing installs keep the device Orlen has already seen and trusted."""
    OrlenIDAuth = AuthRegistry.get("orlen_id")
    auth = OrlenIDAuth(
        "user@example.pl",
        "pw",
        session_data={"device_id": "legacy-random-id", "cookies": []},
    )

    assert _device_cookie(auth) == "legacy-random-id"


def test_interactive_login_drops_stale_cookies_but_keeps_the_device():
    """Reusing a session must not drag expired auth cookies into a fresh login.

    A restored session that could not be refreshed still holds dead Keycloak
    cookies. Sending them makes Keycloak land somewhere unexpected, which the
    login flow reports as a bogus "credentials rejected". The device token has
    to survive, though, or Orlen stops recognising the device.
    """
    OrlenIDAuth = AuthRegistry.get("orlen_id")
    auth = OrlenIDAuth(
        "user@example.pl",
        "pw",
        session_data={
            "device_id": "dev-123",
            "cookies": [
                {
                    "name": "KEYCLOAK_SESSION",
                    "value": "stale",
                    "domain": "ebok.myorlen.pl",
                    "path": "/",
                }
            ],
        },
    )
    assert auth.session.cookies.get("KEYCLOAK_SESSION") == "stale"

    seen = {}

    def capture_jar():
        seen["cookies"] = dict(auth.session.cookies)
        raise RuntimeError("stop before any network call")

    with (
        patch.object(auth, "_try_restore_session_token", return_value=None),
        patch.object(auth, "_init_session", side_effect=capture_jar),
        pytest.raises(RuntimeError),
    ):
        auth.login(allow_interactive=True)

    assert "KEYCLOAK_SESSION" not in seen["cookies"]
    assert seen["cookies"].get("pgnig-ebok-device-token") == "dev-123"


def _html_resp():
    """EBOK answers unknown paths with its HTML landing page and status 200."""
    resp = _mock_resp(text="<!doctype html><html></html>", status_code=200)
    resp.json.side_effect = requests.exceptions.JSONDecodeError("Expecting value", "", 0)
    return resp


def test_fetch_auth_token_uses_current_endpoint(auth):
    with patch.object(auth, "_session") as mock_session:
        mock_session.get.return_value = _mock_resp({"Token": "tok"}, status_code=200)
        assert auth._fetch_auth_token() == "tok"
    url = mock_session.get.call_args.args[0]
    assert url.startswith("https://ebok.myorlen.pl/auth/get-auth-token-v2?")


def test_fetch_auth_token_reports_html_as_runtime_error(auth):
    with patch.object(auth, "_session") as mock_session:
        mock_session.get.return_value = _html_resp()
        with pytest.raises(RuntimeError, match="not JSON"):
            auth._fetch_auth_token()


def test_try_restore_session_token_survives_html_token_response(auth):
    """An HTML answer must fall through to re-authentication, not escape."""
    with patch.object(auth, "_session") as mock_session:
        mock_session.cookies.keys.return_value = ["dummy"]
        mock_session.get.return_value = _html_resp()
        mock_session.post.return_value = _mock_resp({}, status_code=200)
        assert auth._try_restore_session_token() is None


def test_login_never_logs_session_secrets(auth, caplog):
    """Debug logs get pasted into public issues."""
    caplog.set_level("DEBUG")
    with patch.object(auth, "_session") as mock_session:
        mock_session.cookies = MagicMock()
        mock_session.cookies.keys.return_value = []
        mock_session.cookies.__iter__.return_value = iter([("sid", "cookie-SECRET")])
        page = _mock_resp(
            text='<form action="https://oid.orlen.pl/auth?session_code=code-SECRET">'
        )
        done = _mock_resp(text="<html></html>")
        done.url = "https://ebok.myorlen.pl/home?state=state-SECRET"
        mock_session.post.side_effect = [
            _mock_resp({"RedirectUrl": "https://oid.orlen.pl/auth?state=state-SECRET"},
                       text='{"RedirectUrl": "https://oid.orlen.pl/auth?state=state-SECRET"}',
                       status_code=200),
            done,
        ]
        mock_session.get.side_effect = [_mock_resp(), page, _mock_resp({"Token": "tok-SECRET"})]
        auth.login(allow_interactive=True)
    assert "SECRET" not in caplog.text
    assert auth.username not in caplog.text


def test_failed_token_request_does_not_quote_the_reply(auth):
    with patch.object(auth, "_session") as mock_session:
        mock_session.get.return_value = _mock_resp(status_code=500, text="body-SECRET")
        with pytest.raises(RuntimeError, match="status 500") as err:
            auth._fetch_auth_token()
    assert "SECRET" not in str(err.value)


def test_failed_sms_login_does_not_log_the_page(auth, caplog):
    caplog.set_level("DEBUG")
    page = _mock_resp(text="<html>page-SECRET</html>")
    page.url = "https://oid-ws.orlen.pl/login-actions/authenticate?session_code=code-SECRET"
    pending = {
        "username": auth.username,
        "password": "p",
        "device_id": "d",
        "cookies": [],
        "mfa_post_url": "https://oid-ws.orlen.pl/auth?session_code=code-SECRET",
        "mfa_form_fields": {},
        "mfa_field_name": "otp",
    }
    with (
        patch("requests.Session.get", return_value=_mock_resp()),
        patch("requests.Session.post", return_value=page),
        pytest.raises(MfaFailedError),
    ):
        auth.complete_mfa(pending, "123456")
    assert "OrlenID MFA failed" in caplog.text
    assert "SECRET" not in caplog.text
