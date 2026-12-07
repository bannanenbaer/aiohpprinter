# Copyright 2026 Simone Chemelli and contributors
# SPDX-License-Identifier: Apache-2.0

"""Parser for the ``/IoMgmt/Adapters`` endpoint."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiohpprinter.models import HpAdapter
from aiohpprinter.xml import get_path

from .common import boolean, integer, text

if TYPE_CHECKING:
    from typing import Any

_ROOT_PATH = "Adapters.Adapter"
_SIGNAL_PATH = "HardwareConfig.WifiNetwork.SignalInfo"


def parse_adapters(document: dict[str, Any]) -> list[HpAdapter]:
    """Build the list of network adapters from an `Adapters` document."""
    raw = get_path(document, _ROOT_PATH)

    if raw is None:
        return []

    items = raw if isinstance(raw, list) else [raw]

    return [_parse_item(item) for item in items if isinstance(item, dict)]


def _parse_item(item: dict[str, Any]) -> HpAdapter:
    signal_dbm = integer(item, f"{_SIGNAL_PATH}.dBm")

    return HpAdapter(
        name=text(item, "HardwareConfig.Name"),
        connectivity_port_type=text(item, "HardwareConfig.DeviceConnectivityPortType"),
        is_connected=boolean(item, "HardwareConfig.IsConnected", ("true",)),
        mac_address=text(item, "HardwareConfig.MacAddress"),
        signal_strength=integer(item, f"{_SIGNAL_PATH}.SignalStrength"),
        # A powered-off radio reports 0 dBm; a real reading is always negative.
        signal_dbm=signal_dbm if signal_dbm is not None and signal_dbm < 0 else None,
    )
