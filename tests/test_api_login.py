"""Tests for ApiLoginAuth auth method with mocked HTTP."""
import json
import logging
from unittest.mock import MagicMock, patch

import pytest
import requests

from custom_components.pgnig_gas_sensor.auth import AuthRegistry
from custom_components.pgnig_gas_sensor.auth.exceptions import InvalidAuthError


def _make_mock_response(json_data=None, status_code=200, text=""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.text = text
    resp.json.return_value = json_data or {}
    resp.headers = {"Content-Type": "application/json"}
    return resp


@pytest.fixture
def auth():
    cls = AuthRegistry.get("api_login")
    return cls("testuser", "testpass")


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
    assert info.id == "api_login"
    assert info.name == "API Login (legacy)"


def test_login_returns_cached_token(auth):
    auth._cached_token = "cached-token-123"
    with patch.object(auth, "_init_session") as mock_init:
        token = auth.login()
        assert token == "cached-token-123"
        mock_init.assert_not_called()


def test_invalidate_token_clears_cache(auth):
    auth._cached_token = "cached-token-123"
    auth.invalidate_token()
    assert auth._cached_token == ""


def test_login_success(auth):
    with patch.object(auth, "_session") as mock_session:
        mock_session.get.return_value = _make_mock_response(status_code=200)
        mock_session.post.return_value = _make_mock_response(
            {"Token": "real-token-abc"}, status_code=200
        )
        token = auth.login()
        assert token == "real-token-abc"
        assert auth._cached_token == "real-token-abc"


def test_login_raises_on_http_error(auth):
    with patch.object(auth, "_session") as mock_session:
        mock_session.get.return_value = _make_mock_response(status_code=200)
        mock_session.post.return_value = _make_mock_response(status_code=502)
        with pytest.raises(RuntimeError, match="Login failed with status 502"):
            auth.login()


def test_login_raises_on_non_json(auth):
    with patch.object(auth, "_session") as mock_session:
        mock_session.get.return_value = _make_mock_response(status_code=200)
        resp = _make_mock_response(status_code=200)
        resp.json.side_effect = ValueError("Not JSON")
        resp.text = "not json"
        mock_session.post.return_value = resp
        with pytest.raises(RuntimeError, match="non-JSON response"):
            auth.login()


def test_login_raises_on_missing_token(auth):
    with patch.object(auth, "_session") as mock_session:
        mock_session.get.return_value = _make_mock_response(status_code=200)
        mock_session.post.return_value = _make_mock_response(
            {"NotToken": "abc"}, status_code=200
        )
        with pytest.raises(RuntimeError, match="missing 'Token' field"):
            auth.login()


def test_login_posts_to_current_endpoint(auth):
    with patch.object(auth, "_session") as mock_session:
        mock_session.get.return_value = _make_mock_response(status_code=200)
        mock_session.post.return_value = _make_mock_response({"Token": "tok"})
        assert auth.login() == "tok"
    url = mock_session.post.call_args.args[0]
    assert url.startswith("https://ebok.myorlen.pl/auth/login-v3?")


# --- which failures mean "ask the user for new credentials" -------------


def _login_with(auth, response):
    with patch.object(auth, "_session") as mock_session:
        mock_session.get.return_value = _make_mock_response(status_code=200)
        mock_session.post.return_value = response
        return auth.login()


@pytest.mark.parametrize(
    ("status_code", "body"),
    [
        pytest.param(401, {}, id="http_401"),
        pytest.param(400, {"Code": 1001}, id="http_400_with_code"),
        pytest.param(200, {"Code": 1018, "Token": None}, id="http_200_with_code"),
    ],
)
def test_rejected_credentials_raise_invalid_auth(auth, status_code, body):
    """Only an AuthError makes Home Assistant ask for a new password."""
    with pytest.raises(InvalidAuthError):
        _login_with(auth, _make_mock_response(body, status_code=status_code))


@pytest.mark.parametrize(
    ("status_code", "body"),
    [
        pytest.param(500, {}, id="server_error"),
        pytest.param(503, {"Code": 1001}, id="unavailable_with_code"),
        pytest.param(429, {}, id="rate_limited"),
        pytest.param(400, {"Code": 1, "Fields": ["DeviceId"]}, id="request_format"),
    ],
)
def test_other_failures_do_not_blame_the_credentials(auth, status_code, body):
    """An outage or API change must be retried, not turned into a password prompt."""
    with pytest.raises(RuntimeError):
        _login_with(auth, _make_mock_response(body, status_code=status_code))


# --- secrets stay out of the log ----------------------------------------

SECRETS = ("tok-SECRET-0123456789abcdef", "auto-SECRET", "cookie-SECRET", "testuser", "testpass")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"Token": SECRETS[0], "AutomaticLoginToken": SECRETS[1]}, id="success"),
        pytest.param({"Code": 0, "AutomaticLoginToken": SECRETS[1]}, id="missing_token"),
        pytest.param({"Code": 1001, "AutomaticLoginToken": SECRETS[1]}, id="rejected"),
    ],
)
def test_login_never_logs_or_raises_secrets(auth, caplog, body):
    caplog.set_level(logging.DEBUG)
    response = _make_mock_response(body, status_code=200, text=json.dumps(body))
    error = ""
    with patch.object(auth, "_session") as mock_session:
        mock_session.cookies = {"session": SECRETS[2]}
        mock_session.get.return_value = _make_mock_response(status_code=200)
        mock_session.post.return_value = response
        try:
            auth.login()
        except Exception as err:  # noqa: BLE001 - the message is what is under test
            error = str(err)
    for secret in SECRETS:
        assert secret not in caplog.text
        assert secret not in error
    assert SECRETS[0][:20] not in caplog.text
