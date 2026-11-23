# Copyright 2026 Simone Chemelli and contributors
# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: PLR2004

"""Tests for the JSON CDM fallback (newer HP firmware without /DevMgmt)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from aiohpprinter.parsers import (
    parse_cdm_consumables,
    parse_cdm_device,
    parse_cdm_printer_usage,
    parse_cdm_scanner_usage,
    parse_cdm_status,
)
from tests.conftest import RouteResponse

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from aiohpprinter.client import HpPrinter

    MakePrinter = Callable[..., Awaitable[HpPrinter]]

FIXTURE = Path(__file__).parent / "fixtures_cdm" / "hp_color_laserjet_pro_mfp_3302"


def _load(name: str) -> dict:
    return json.loads((FIXTURE / name).read_text())


def _json(name: str) -> RouteResponse:
    return RouteResponse(
        body=(FIXTURE / name).read_text(), content_type="application/json"
    )


def test_parse_cdm_status() -> None:
    """CDM status values map onto the XML status categories."""
    status = parse_cdm_status(_load("cdm_system_status.json"))
    assert status.device_status == "inpowersave"
    assert status.status == "in_power_save"


def test_parse_cdm_device() -> None:
    """Identity fields map onto `HpPrinterDevice`."""
    device = parse_cdm_device(_load("cdm_system_identity.json"))
    assert device.make_and_model == "HP Color LaserJet Pro MFP 3302"
    assert device.serial_number == "VNF0000000"
    assert device.sku_identifier == "3302fdwg"
    assert device.firmware_revision == "6.28.3.30-202606111700"
    assert device.firmware_date is not None
    assert device.firmware_date.year == 2026


def test_parse_cdm_consumables() -> None:
    """Toner cartridges are keyed by color code with level state and part number."""
    consumables = parse_cdm_consumables(_load("cdm_supply_suppliesPublic.json"))
    assert list(consumables) == ["C", "K", "M", "Y"]
    black = consumables["K"]
    assert black.color == "black"
    assert black.state == "veryLow"
    assert black.product_number == "W2190A"
    assert black.max_capacity == 600
    assert black.brand == "HP"
    assert black.percentage_level_remaining is None


def test_parse_cdm_usage() -> None:
    """Lifetime counters map onto printer and scanner usage."""
    counters = _load("cdm_deviceUsage_lifetimeCounters.json")
    usage = parse_cdm_printer_usage(counters)
    assert usage.total_impressions == 826
    assert usage.color_impressions == 570
    assert usage.duplex_sheets == 290
    assert parse_cdm_scanner_usage(counters).adf_images == 271


async def test_update_falls_back_to_cdm(make_printer: MakePrinter) -> None:
    """A 404 on ProductStatusDyn.xml switches the client to the CDM endpoints."""
    printer = await make_printer(
        {
            "/DevMgmt/ProductStatusDyn.xml": RouteResponse(status=404, body=""),
            "/cdm/system/v1/status": _json("cdm_system_status.json"),
            "/cdm/system/v1/identity": _json("cdm_system_identity.json"),
            "/cdm/supply/v1/suppliesPublic": _json("cdm_supply_suppliesPublic.json"),
            "/cdm/deviceUsage/v1/lifetimeCounters": _json(
                "cdm_deviceUsage_lifetimeCounters.json"
            ),
        }
    )
    data = await printer.update()

    assert data.online is True
    assert printer.uses_cdm is True
    assert data.device is not None
    assert data.device.serial_number == "VNF0000000"
    assert data.status is not None
    assert data.status.device_status == "inpowersave"
    assert set(data.consumables) == {"C", "K", "M", "Y"}
    assert data.printer_usage is not None
    assert data.printer_usage.total_impressions == 826


async def test_update_offline_when_neither_protocol_answers(
    make_printer: MakePrinter,
) -> None:
    """Without XML and CDM status the printer is reported offline."""
    printer = await make_printer(
        {"/DevMgmt/ProductStatusDyn.xml": RouteResponse(status=404, body="")}
    )
    data = await printer.update()

    assert data.online is False


async def test_device_falls_back_to_cdm(make_printer: MakePrinter) -> None:
    """`device()` alone (as the Home Assistant config flow calls it) detects CDM."""
    printer = await make_printer(
        {
            "/DevMgmt/ProductConfigDyn.xml": RouteResponse(status=404, body=""),
            "/cdm/system/v1/identity": _json("cdm_system_identity.json"),
            "/cdm/system/v1/status": _json("cdm_system_status.json"),
        }
    )
    device = await printer.device()
    status = await printer.status()

    assert device.serial_number == "VNF0000000"
    assert printer.uses_cdm is True
    assert status.device_status == "inpowersave"
