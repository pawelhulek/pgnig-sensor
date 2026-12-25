"""Tests for auth module: AuthRegistry, AuthMethod, device id."""
import re

from custom_components.pgnig_gas_sensor.auth import (
    AuthRegistry,
    AuthMethod,
    new_device_id,
    AuthMethodInfo,
)


def test_device_id_format():
    result = new_device_id()
    assert re.match(r"^[0-9a-f]{32}$", result)


def test_device_id_is_random():
    """Orlen trusts the device token to skip the SMS challenge, so it must not
    be recomputable from the username: two calls must never collide.

    Stability across restarts comes from persisting the generated value with
    the config entry and the exported session, not from deriving it from
    account data.
    """
    assert new_device_id() != new_device_id()


def test_device_id_does_not_leak_the_username():
    assert "same@user.com" not in new_device_id()


def test_auth_registry_contains_registered_methods():
    ids = AuthRegistry.get_ids()
    assert "api_login" in ids
    assert "orlen_id" in ids


def test_auth_registry_get_known():
    cls = AuthRegistry.get("api_login")
    assert cls is not None
    assert issubclass(cls, AuthMethod)


def test_auth_registry_get_unknown():
    assert AuthRegistry.get("nonexistent_method") is None


def test_auth_registry_list():
    infos = AuthRegistry.list()
    assert len(infos) >= 2
    info_ids = [i.id for i in infos]
    assert "api_login" in info_ids
    assert "orlen_id" in info_ids
    for info in infos:
        assert isinstance(info, AuthMethodInfo)


def test_auth_registry_get_ids():
    ids = AuthRegistry.get_ids()
    assert "api_login" in ids
    assert "orlen_id" in ids
    assert len(ids) >= 2


def test_auth_method_abc_cannot_instantiate():
    try:
        AuthMethod()
        assert False, "Should have raised TypeError"
    except TypeError:
        pass
