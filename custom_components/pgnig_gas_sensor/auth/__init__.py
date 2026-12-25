"""Authentication method abstraction for Orlen EBOK."""
from __future__ import annotations

import secrets
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Optional

import requests

from ..const import CONF_DEVICE_ID, CONF_ORLEN_SESSION


@dataclass
class AuthMethodInfo:
    id: str
    name: str
    description: str


class AuthMethod(ABC):
    #: Last token handed out by login(); subclasses set this when they fetch one.
    _cached_token: str = ""
    #: Device token Orlen recognises the install by; subclasses set this.
    _device_id: str = ""

    @property
    def device_id(self) -> str:
        """The device token this install presents to Orlen."""
        return self._device_id

    @property
    def cached_token(self) -> str:
        """The token currently held, or "" when there is none."""
        return self._cached_token

    def restore_token(self, token: str) -> None:
        """Put back a token that was dropped for a refresh that then failed."""
        self._cached_token = token

    @property
    @abstractmethod
    def info(self) -> AuthMethodInfo:
        pass

    @property
    @abstractmethod
    def session(self) -> requests.Session:
        pass

    @abstractmethod
    def login(self) -> str:
        pass

    @abstractmethod
    def invalidate_token(self) -> None:
        pass


class AuthRegistry:
    _methods: dict[str, type[AuthMethod]] = {}

    @classmethod
    def register(cls, method_class: type[AuthMethod]) -> type[AuthMethod]:
        instance = method_class("", "")
        cls._methods[instance.info.id] = method_class
        return method_class

    @classmethod
    def get(cls, method_id: str) -> Optional[type[AuthMethod]]:
        return cls._methods.get(method_id)

    @classmethod
    def list(cls) -> list[AuthMethodInfo]:
        return [m("", "").info for m in cls._methods.values()]

    @classmethod
    def get_ids(cls) -> list[str]:
        return list(cls._methods.keys())


def new_device_id() -> str:
    """A fresh random device token, 32 hex characters.

    Orlen remembers a device by the `pgnig-ebok-device-token` cookie and only
    challenges an unrecognised one with an SMS code. The token must therefore
    be unpredictable: deriving it from the username (as an earlier revision
    did) let anyone who knew the account name recompute the token Orlen uses
    to recognise a trusted device. Stability across restarts comes from
    persisting the generated value with the config entry and the exported
    session, not from deriving it from account data.
    """
    return secrets.token_hex(16)


def stored_device_id(entry_data: Mapping[str, Any]) -> str | None:
    """The device token a config entry already has, if any.

    The one in the session wins: it is the device Orlen has seen and trusted.
    """
    session = entry_data.get(CONF_ORLEN_SESSION) or {}
    return session.get("device_id") or entry_data.get(CONF_DEVICE_ID)


from .api_login import ApiLoginAuth  # noqa: E402
from .exceptions import (  # noqa: E402
    AuthError,
    InvalidAuthError,
    MfaFailedError,
    MfaRequired,
    SessionExpiredError,
)
from .orlen_id import OrlenIDAuth  # noqa: E402
