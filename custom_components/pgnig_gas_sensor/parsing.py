"""Read Orlen EBOK replies without depending on fields nobody uses.

The EBOK API is undocumented and changes without notice. Only the fields the
integration cannot work without are required, and a missing one is reported by
name; everything else becomes None (or a neutral default) when it is absent.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, TypeVar

import dateutil.parser

_LOGGER = logging.getLogger(__name__)

T = TypeVar("T")


class ApiFormatError(ValueError):
    """Orlen's reply no longer has the shape this integration understands."""


class ApiResponseError(RuntimeError):
    """Orlen answered with an error code instead of data."""


def required(obj: Mapping[str, Any], key: str, convert: Callable[[Any], T]) -> T:
    """Convert a field the integration cannot work without."""
    value = obj.get(key)
    if value is None:
        raise ApiFormatError(f"Orlen's reply has no '{key}' value")
    return _convert(key, value, convert)


def present(
    obj: Mapping[str, Any], key: str, convert: Callable[[Any], T], default: T
) -> T:
    """Convert a field that must be sent but may be null on a single record.

    A field missing altogether means it was renamed, and defaulting it would
    quietly report wrong figures. A null only means this record has no value.
    """
    if key not in obj:
        raise ApiFormatError(f"Orlen's reply has no '{key}' value")
    value = obj[key]
    return default if value is None else _convert(key, value, convert)


def optional(
    obj: Mapping[str, Any], key: str, convert: Callable[[Any], T]
) -> T | None:
    """Convert a field that may be absent or null."""
    value = obj.get(key)
    if value is None or value == "":
        return None
    try:
        return _convert(key, value, convert)
    except ApiFormatError as err:
        _LOGGER.debug("Ignoring an optional field: %s", err)
        return None


def parse_list(
    reply: Any, key: str, parse_item: Callable[[Mapping[str, Any]], T]
) -> list[T]:
    """Parse the list a reply carries, telling "no data" from "something broke"."""
    if not isinstance(reply, Mapping):
        raise ApiFormatError(f"Orlen's reply is not an object, so it has no '{key}'")

    code = reply.get("Code")
    items = reply.get(key)
    if code and not items:
        raise ApiResponseError(
            f"Orlen answered with error code {code}: {reply.get('Message')}"
        )
    if key not in reply:
        raise ApiFormatError(f"Orlen's reply has no '{key}' list")
    if items is None:
        return []
    if not isinstance(items, list):
        raise ApiFormatError(f"'{key}' in Orlen's reply is not a list")
    return [_parse_item(key, item, parse_item) for item in items]


def to_datetime(value: Any) -> datetime:
    return dateutil.parser.parse(value)


def _convert(key: str, value: Any, convert: Callable[[Any], T]) -> T:
    try:
        return convert(value)
    except (TypeError, ValueError, OverflowError) as err:
        raise ApiFormatError(
            f"'{key}' in Orlen's reply has an unexpected value"
        ) from err


def _parse_item(
    key: str, item: Any, parse_item: Callable[[Mapping[str, Any]], T]
) -> T:
    if not isinstance(item, Mapping):
        raise ApiFormatError(f"An entry of '{key}' in Orlen's reply is not an object")
    return parse_item(item)
