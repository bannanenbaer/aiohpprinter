# Copyright 2026 Simone Chemelli and contributors
# SPDX-License-Identifier: Apache-2.0

"""Typed field extraction helpers shared by the per-endpoint parsers.

Every helper resolves a dotted path (see :func:`aiohpprinter.xml.get_path`)
against a parsed document and converts it to the requested type, returning
`None` for anything missing or that fails to convert - printer firmware
frequently omits optional elements, and that must never break parsing.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from aiohpprinter.xml import get_path

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import Any

# Printers without a real-time clock report dates around the Unix epoch.
_UNSET_CLOCK_MAX_YEAR = 1976


def as_list(value: Any) -> list[Any]:  # noqa: ANN401
    """Return `value` as a list: XML repeats an element only when it occurs twice."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def first(value: Any) -> Any:  # noqa: ANN401
    """Return the first item of a repeated element, or `value` itself."""
    items = as_list(value)
    return items[0] if items else None


def text(data: Mapping[str, Any] | None, path: str) -> str | None:
    """Return the string found at `path`, or `None` if missing/blank.

    Some elements carry a `PEID` (parameter ID) attribute on some printer
    models/firmware and not others, which changes how the XML layer
    represents them: a bare value versus a `{"@PEID": ..., "#text": ...}`
    dict. Both shapes resolve to the same text here so a parser field does
    not need to special-case attribute presence.

    JSON documents (the CDM API) also carry numbers; those are returned in
    their decimal text form, so :func:`integer` and :func:`number` accept
    them too. Booleans are not text and resolve to `None`.
    """
    value = get_path(data, path)

    if isinstance(value, dict):
        value = value.get("#text")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)

    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None

    return None


def first_text(data: Mapping[str, Any] | None, path: str) -> str | None:
    """Return the text of the first element at `path`, which may repeat."""
    return text({"value": first(get_path(data, path))}, "value")


def integer(data: Mapping[str, Any] | None, path: str) -> int | None:
    """Return the integer found at `path`, or `None` if missing/invalid."""
    value = text(data, path)

    if value is None:
        return None

    try:
        return int(value)
    except ValueError:
        return None


def number(data: Mapping[str, Any] | None, path: str) -> float | None:
    """Return the float found at `path`, or `None` if missing/invalid."""
    value = text(data, path)

    if value is None:
        return None

    try:
        return float(value)
    except ValueError:
        return None


def percentage(data: Mapping[str, Any] | None, path: str) -> float | None:
    """Return the 0-100 percentage at `path`, `None` for out-of-range sentinels."""
    value = number(data, path)

    if value is None or not 0 <= value <= 100:  # noqa: PLR2004
        return None

    return value


def boolean(
    data: Mapping[str, Any] | None,
    path: str,
    true_values: tuple[str, ...],
) -> bool | None:
    """Return whether the value at `path` matches one of `true_values`."""
    value = text(data, path)

    if value is None:
        return None

    return value.lower() in true_values


def timestamp(data: Mapping[str, Any] | None, path: str) -> datetime | None:
    """Return the ISO-8601 timestamp found at `path`, or `None`."""
    value = text(data, path)

    if value is None:
        return None

    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None

    return parsed if parsed.year > _UNSET_CLOCK_MAX_YEAR else None
