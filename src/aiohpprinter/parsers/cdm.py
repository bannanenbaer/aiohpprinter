# Copyright 2026 Simone Chemelli and contributors
# SPDX-License-Identifier: Apache-2.0

"""Parsers for the JSON "CDM" endpoints of newer HP embedded web servers.

Recent HP firmware (for example the HP Color LaserJet Pro MFP 3301-3304
family, firmware 6.x) replaced the ``/DevMgmt/*.xml`` pages with a JSON API
under ``/cdm/``. ``/DevMgmt/ProductStatusDyn.xml`` answers HTTP 404 there.
The endpoints parsed here answer without authentication:

- ``/cdm/system/v1/status`` - operational status.
- ``/cdm/system/v1/identity`` - model, serial number, firmware.
- ``/cdm/supply/v1/suppliesPublic`` - ink/toner supplies (level state,
  order part number, capacity; no percentage).
- ``/cdm/deviceUsage/v1/lifetimeCounters`` - page, scan and fax counters.

They map onto the same models as the XML endpoints, so callers do not need
to know which protocol a printer speaks. A model field is only filled where
the CDM value means the same as its XML counterpart; everything else stays
`None` (for example a consumable's ``family_name``, ``usage_state`` and
``max_capacity``, whose CDM look-alikes ``productNumber``, ``supplyState``
and a page-based ``capacity`` mean something else). The scan application
counters (:class:`~aiohpprinter.models.HpScanUsage`) have no CDM
counterpart at all.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from aiohpprinter.models import (
    HpConsumable,
    HpCopyUsage,
    HpFaxUsage,
    HpPrinterDevice,
    HpPrinterStatus,
    HpPrinterUsage,
    HpScannerUsage,
)
from aiohpprinter.xml import get_path

from .common import as_list, integer, text, timestamp

if TYPE_CHECKING:
    from typing import Any

#: ``supplyType`` values of ink/toner supplies; other supplies (imaging
#: drums, toner collection units, ...) are not consumables in this model.
CDM_MARKING_SUPPLY_TYPES = frozenset({"inkCartridge", "tonerCartridge"})


def parse_cdm_status(document: dict[str, Any]) -> HpPrinterStatus:
    """Build status data from ``/cdm/system/v1/status``.

    CDM reports camelCase values such as ``"inPowerSave"``; lowercased they
    match the XML ``StatusCategory`` values (``"inpowersave"``, ``"ready"``).
    """
    status = text(document, "status")

    return HpPrinterStatus(device_status=status.lower() if status else None)


def parse_cdm_device(document: dict[str, Any]) -> HpPrinterDevice:
    """Build device identity data from ``/cdm/system/v1/identity``."""
    return HpPrinterDevice(
        make_and_model=text(document, "makeAndModel.name")
        or text(document, "makeAndModel.base"),
        make_and_model_family=text(document, "makeAndModel.family"),
        sku_identifier=text(document, "skuIdentifier"),
        serial_number=text(document, "serialNumber"),
        product_number=text(document, "productNumber"),
        manufacturer_name=text(document, "manufacturer"),
        firmware_revision=text(document, "firmwareVersion"),
        firmware_date=_date_code(text(document, "firmwareDateCode")),
        uuid=text(document, "deviceUuid"),
        service_id=text(document, "serviceId"),
    )


def parse_cdm_consumables(document: dict[str, Any]) -> dict[str, HpConsumable]:
    """Build ink/toner consumables, keyed by color code, from ``suppliesPublic``.

    Only supplies whose ``supplyType`` is in :data:`CDM_MARKING_SUPPLY_TYPES`
    are returned. The public endpoint has no percentage, so
    ``percentage_level_remaining`` stays `None` and ``state`` carries the
    level state (``"ok"``, ``"low"``, ``"veryLow"``, ...).
    """
    consumables: dict[str, HpConsumable] = {}

    for item in as_list(get_path(document, "suppliesList")):
        if not isinstance(item, dict):
            continue
        if text(item, "supplyType") not in CDM_MARKING_SUPPLY_TYPES:
            continue
        consumable_id = text(item, "supplyColorCode")
        if consumable_id is None:
            continue

        consumables[consumable_id] = HpConsumable(
            consumable_id=consumable_id,
            consumable_type=text(item, "cartridgeConfiguration"),
            state=text(item, "levelState"),
            brand=text(item, "brand"),
            station=text(item, "slot"),
            selectibility_number=text(item, "orderSelectabilityNumber"),
            manufactured_at=timestamp(item, "manufactureDate"),
            serial_number=text(item, "serialNumber"),
            product_number=text(item, "orderPartNumber"),
            unique_id=text(item, "supplyUniqueId"),
        )

    return {key: consumables[key] for key in sorted(consumables)}


def parse_cdm_printer_usage(document: dict[str, Any]) -> HpPrinterUsage:
    """Build printer engine counters from ``lifetimeCounters``."""
    return HpPrinterUsage(
        total_impressions=integer(document, "printUsage.impressions.total"),
        monochrome_impressions=integer(document, "printUsage.impressions.monochrome"),
        color_impressions=integer(document, "printUsage.impressions.color"),
        simplex_sheets=integer(document, "printUsage.sheets.simplex"),
        duplex_sheets=integer(document, "printUsage.sheets.duplex"),
    )


def parse_cdm_scanner_usage(document: dict[str, Any]) -> HpScannerUsage:
    """Build scanner engine counters from ``lifetimeCounters``."""
    return HpScannerUsage(
        scan_images=integer(document, "scanUsage.totalImages"),
        adf_images=integer(document, "scanUsage.adfImages"),
    )


def parse_cdm_copy_usage(document: dict[str, Any]) -> HpCopyUsage:
    """Build copy application counters from ``lifetimeCounters``."""
    return HpCopyUsage(
        total_impressions=integer(document, "printUsage.copyImpressions.total"),
        monochrome_impressions=integer(
            document, "printUsage.copyImpressions.monochrome"
        ),
        color_impressions=integer(document, "printUsage.copyImpressions.color"),
    )


def parse_cdm_fax_usage(document: dict[str, Any]) -> HpFaxUsage:
    """Build fax application counters from ``lifetimeCounters``."""
    return HpFaxUsage(
        total_impressions=integer(document, "printUsage.faxInImpressions.total"),
        images_received_from_pc=integer(document, "faxUsage.receivedFromPcImages"),
    )


def _date_code(value: str | None) -> datetime | None:
    """Parse a CDM date code such as ``"202606111700"`` (UTC)."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y%m%d%H%M").replace(tzinfo=UTC)
    except ValueError:
        return None
