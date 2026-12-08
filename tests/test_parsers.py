# Copyright 2026 Simone Chemelli and contributors
# SPDX-License-Identifier: Apache-2.0

"""Parser tests: fixture-driven regression suite plus targeted edge cases.

The fixture-driven tests in this file are what makes adding support for a
new printer model a matter of dropping XML files into
`tests/fixtures/<model>/` rather than writing new test functions - see
`discover_fixtures()` in `conftest.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from aiohpprinter.models import HpLogEvent, HpPreviousCartridge
from aiohpprinter.parsers import (
    parse_adapters,
    parse_cdm_consumables,
    parse_cdm_copy_usage,
    parse_cdm_device,
    parse_cdm_fax_usage,
    parse_cdm_printer_usage,
    parse_cdm_scanner_usage,
    parse_cdm_status,
    parse_consumables,
    parse_copy_usage,
    parse_device,
    parse_eprint,
    parse_fax_usage,
    parse_genuine_supplies_only,
    parse_io_config,
    parse_logs,
    parse_printer_usage,
    parse_scan_usage,
    parse_scanner_usage,
    parse_status,
    parse_wifi,
)
from aiohpprinter.parsers.common import boolean, integer, number, text, timestamp
from aiohpprinter.xml import parse_document, parse_json_document
from tests.conftest import (
    discover_fixtures,
    is_cdm_fixture,
    load_document,
    load_expected,
    to_json_safe,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

FIXTURE_DIRS = discover_fixtures()

#: Golden keys backed by exactly one endpoint document each.
_SINGLE_DOCUMENT_PARSERS: dict[str, tuple[str, Callable[[dict[str, Any]], Any]]] = {
    "device": ("ProductConfigDyn.xml", parse_device),
    "status": ("ProductStatusDyn.xml", parse_status),
    "adapters": ("Adapters.xml", parse_adapters),
    "eprint": ("ePrintConfigDyn.xml", parse_eprint),
    "wifi": ("NetAppsSecureDyn.xml", parse_wifi),
    "printer_usage": ("ProductUsageDyn.xml", parse_printer_usage),
    "scanner_usage": ("ProductUsageDyn.xml", parse_scanner_usage),
    "scan_usage": ("ProductUsageDyn.xml", parse_scan_usage),
    "copy_usage": ("ProductUsageDyn.xml", parse_copy_usage),
    "fax_usage": ("ProductUsageDyn.xml", parse_fax_usage),
    "io_config": ("IOConfigDyn.xml", parse_io_config),
    "genuine_supplies_only": ("ConsumableConfigDyn.xml", parse_genuine_supplies_only),
    "logs": ("ProductLogsDyn.xml", parse_logs),
}


#: The same, for fixtures of printers that only speak the JSON CDM API.
_CDM_PARSERS: dict[str, tuple[str, Callable[[dict[str, Any]], Any]]] = {
    "device": ("cdm_system_identity.json", parse_cdm_device),
    "status": ("cdm_system_status.json", parse_cdm_status),
    "consumables": ("cdm_supply_suppliesPublic.json", parse_cdm_consumables),
    "printer_usage": ("cdm_deviceUsage_lifetimeCounters.json", parse_cdm_printer_usage),
    "scanner_usage": ("cdm_deviceUsage_lifetimeCounters.json", parse_cdm_scanner_usage),
    "copy_usage": ("cdm_deviceUsage_lifetimeCounters.json", parse_cdm_copy_usage),
    "fax_usage": ("cdm_deviceUsage_lifetimeCounters.json", parse_cdm_fax_usage),
}


def _parse_golden_key(fixture_dir: Path, key: str) -> Any:  # noqa: ANN401
    if is_cdm_fixture(fixture_dir):
        filename, parser = _CDM_PARSERS[key]
    elif key == "consumables":
        return parse_consumables(
            load_document(fixture_dir, "ConsumableConfigDyn.xml"),
            load_document(fixture_dir, "ProductUsageDyn.xml"),
        )
    else:
        filename, parser = _SINGLE_DOCUMENT_PARSERS[key]
    document = load_document(fixture_dir, filename)
    assert document is not None, (
        f"{fixture_dir.name}/expected.json references {key} but has no {filename}"
    )
    return parser(document)


def _golden_cases() -> list[tuple[Path, str]]:
    return [
        (fixture_dir, key)
        for fixture_dir in FIXTURE_DIRS
        for key in load_expected(fixture_dir)
    ]


_GOLDEN_CASES = _golden_cases()


@pytest.mark.parametrize(
    ("fixture_dir", "key"),
    _GOLDEN_CASES,
    ids=[f"{fixture_dir.name}-{key}" for fixture_dir, key in _GOLDEN_CASES],
)
def test_fixture_matches_expected(fixture_dir: Path, key: str) -> None:
    """A fixture's parsed value for `key` matches its golden `expected.json`."""
    expected = load_expected(fixture_dir)[key]

    actual = to_json_safe(_parse_golden_key(fixture_dir, key))

    assert actual == expected


@pytest.mark.parametrize("fixture_dir", FIXTURE_DIRS, ids=lambda p: p.name)
def test_fixture_endpoints_parse_without_error(fixture_dir: Path) -> None:
    """Every XML/JSON document present in a fixture parses without raising."""
    xml_files = list(fixture_dir.glob("*.xml"))
    json_files = [p for p in fixture_dir.glob("*.json") if p.name != "expected.json"]

    assert xml_files or json_files, f"{fixture_dir.name} has no fixture documents"

    for xml_path in xml_files:
        assert parse_document(xml_path.read_text(encoding="utf-8"))
    for json_path in json_files:
        assert parse_json_document(json_path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("element", "expected"),
    [
        pytest.param("<PasswordStatus>set</PasswordStatus>", True, id="set"),
        pytest.param("<PasswordStatus>notSet</PasswordStatus>", False, id="not_set"),
        pytest.param("<PasswordStatus>other</PasswordStatus>", None, id="unexpected"),
        pytest.param("", None, id="missing"),
    ],
)
def test_device_admin_password_set(element: str, expected: bool | None) -> None:
    """Only `set`/`notSet` map to a bool; anything else stays unknown."""
    document = parse_document(
        "<ProductConfigDyn><ProductInformation>"
        f"{element}"
        "</ProductInformation></ProductConfigDyn>"
    )

    assert parse_device(document).admin_password_set is expected


def test_status_uses_first_entry_when_the_printer_reports_several() -> None:
    """Multiple `Status` entries: the overall category is the first one."""
    document = parse_document(
        "<ProductStatusDyn>"
        "<Status><StatusCategory>processing</StatusCategory></Status>"
        "<Status><StatusCategory>ready</StatusCategory></Status>"
        "</ProductStatusDyn>"
    )

    status = parse_status(document)

    assert status.device_status == "processing"


@pytest.mark.parametrize(
    ("entries", "expected_status", "expected_message"),
    [
        pytest.param(
            "<Status><StatusCategory>genuineHP</StatusCategory></Status>"
            "<Status><StatusCategory>inPowerSave</StatusCategory>"
            '<LocString lang="en">Power Save</LocString></Status>',
            "inpowersave",
            "Power Save",
            id="genuinehp-then-real",
        ),
        pytest.param(
            "<Status><StatusCategory>genuineHP</StatusCategory>"
            '<LocString lang="en">First</LocString></Status>'
            "<Status><StatusCategory>genuineHP</StatusCategory>"
            '<LocString lang="en">Second</LocString></Status>',
            "genuinehp",
            "First",
            id="only-informational",
        ),
        pytest.param(
            "<Status><StatusCategory>cartridgeLow</StatusCategory></Status>"
            "<Status><StatusCategory>inPowerSave</StatusCategory>"
            '<LocString lang="en">Power Save</LocString></Status>',
            "inpowersave",
            "Power Save",
            id="cartridgelow-then-real",
        ),
    ],
)
def test_status_skips_informational_entries(
    entries: str, expected_status: str, expected_message: str
) -> None:
    """Informational entries are skipped in favour of the real status."""
    document = parse_document(f"<ProductStatusDyn>{entries}</ProductStatusDyn>")
    status = parse_status(document)
    assert status.device_status == expected_status
    assert status.message == expected_message


def test_status_missing_document_section_is_none() -> None:
    """A `ProductStatusDyn` document without a `Status` section is tolerated."""
    status = parse_status(parse_document("<ProductStatusDyn/>"))

    assert status.device_status is None
    assert status.message is None


def test_status_message_uses_first_loc_string() -> None:
    """Several `LocString` entries: the message is the first one."""
    document = parse_document(
        "<ProductStatusDyn><Status>"
        "<StatusCategory>ready</StatusCategory>"
        '<LocString lang="en">Ready</LocString>'
        '<LocString lang="it">Pronto</LocString>'
        "</Status></ProductStatusDyn>"
    )

    assert parse_status(document).message == "Ready"


def test_io_config_without_network_adaptor_is_empty() -> None:
    """Only a USB port reported: there is no network adaptor data."""
    document = parse_document(
        "<IOConfigDyn><IOAdaptorConfig>"
        "<DeviceConnectivityPortType>usb</DeviceConnectivityPortType>"
        "</IOAdaptorConfig></IOConfigDyn>"
    )

    io_config = parse_io_config(document)

    assert io_config.connectivity_port_type is None
    assert io_config.total_packets_received is None


def test_io_config_network_status_uses_first_ip_version() -> None:
    """With IPv4 and IPv6 entries, the network status is the IPv4 one."""
    document = parse_document(
        "<IOConfigDyn><IOAdaptorConfig>"
        "<DeviceConnectivityPortType>ethernet</DeviceConnectivityPortType>"
        "<NetworkAdaptorConfig>"
        "<IPVersionConfig><NetworkStatus>ready</NetworkStatus></IPVersionConfig>"
        "<IPVersionConfig><NetworkStatus>notReady</NetworkStatus></IPVersionConfig>"
        "</NetworkAdaptorConfig>"
        "</IOAdaptorConfig></IOConfigDyn>"
    )

    io_config = parse_io_config(document)

    assert io_config.connectivity_port_type == "ethernet"
    assert io_config.network_status == "ready"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("1970-01-01", None, id="epoch"),
        pytest.param("1976-12-31", None, id="last-unset-year"),
        pytest.param("1977-01-01", "1977-01-01T00:00:00", id="first-valid-year"),
    ],
)
def test_timestamp_treats_unset_clock_dates_as_missing(
    value: str, expected: str | None
) -> None:
    """Printers without a real-time clock report dates up to 1976; those are unset."""
    assert to_json_safe(timestamp({"Value": value}, "Value")) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("-128", None, id="unknown"),
        pytest.param("-1", None, id="below-range"),
        pytest.param("0", 0.0, id="empty"),
        pytest.param("100", 100.0, id="full"),
        pytest.param("101", None, id="above-range"),
    ],
)
def test_consumables_raw_level_outside_percentage_range_is_none(
    value: str, expected: float | None
) -> None:
    """Raw levels outside 0-100 (such as the -128 sentinel) resolve to `None`."""
    usage = parse_document(
        "<ProductUsageDyn><ConsumableSubunit><Consumable>"
        "<MarkerColor>Black</MarkerColor>"
        f"<ConsumableRawPercentageLevelRemaining>{value}"
        "</ConsumableRawPercentageLevelRemaining>"
        "</Consumable></ConsumableSubunit></ProductUsageDyn>"
    )

    assert parse_consumables(None, usage)["K"].raw_percentage_level_remaining == (
        expected
    )


@pytest.mark.parametrize(
    ("element", "attribute"),
    [
        pytest.param("DrumLife", "drum_life", id="drum"),
        pytest.param("DeveloperLife", "developer_life", id="developer"),
        pytest.param(
            "EngineTonerRemaining", "engine_toner_remaining", id="engine_toner"
        ),
    ],
)
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("127", None, id="unknown"),
        pytest.param("72", 72, id="known"),
        pytest.param("-7", -7, id="negative"),
    ],
)
def test_previous_cartridge_unknown_wear_is_none(
    element: str, attribute: str, value: str, expected: int | None
) -> None:
    """A previous cartridge wear value of 127 means unknown."""
    config = parse_document(
        "<ConsumableConfigDyn><ConsumableInfo>"
        "<ConsumableLabelCode>K</ConsumableLabelCode>"
        f"<PreviousCartridgeData><{element}>{value}</{element}>"
        "</PreviousCartridgeData>"
        "</ConsumableInfo></ConsumableConfigDyn>"
    )

    previous = parse_consumables(config, None)["K"].previous_cartridge

    assert previous is not None
    assert getattr(previous, attribute) == expected


def test_previous_cartridge_does_not_shadow_installed_cartridge() -> None:
    """Fields repeated inside `PreviousCartridgeData` stay with the previous one."""
    config = parse_document(
        "<ConsumableConfigDyn><ConsumableInfo>"
        "<ConsumableLabelCode>K</ConsumableLabelCode>"
        "<PreviousCartridgeData>"
        "<ProductNumber>OLD-PN</ProductNumber>"
        "<SerialNumber>OLD-SN</SerialNumber>"
        "<Manufacturer><Date>2020-01-01</Date></Manufacturer>"
        "</PreviousCartridgeData>"
        "<ProductNumber>NEW-PN</ProductNumber>"
        "<SerialNumber>NEW-SN</SerialNumber>"
        "<Manufacturer><Date>2024-02-06</Date></Manufacturer>"
        "</ConsumableInfo></ConsumableConfigDyn>"
    )

    consumable = parse_consumables(config, None)["K"]

    assert consumable.product_number == "NEW-PN"
    assert consumable.serial_number == "NEW-SN"
    assert to_json_safe(consumable.manufactured_at) == "2024-02-06T00:00:00"
    assert consumable.previous_cartridge == HpPreviousCartridge(
        product_number="OLD-PN", serial_number="OLD-SN"
    )


def test_previous_cartridge_is_none_when_absent() -> None:
    """A consumable without `PreviousCartridgeData` has no previous cartridge."""
    config = parse_document(
        "<ConsumableConfigDyn><ConsumableInfo>"
        "<ConsumableLabelCode>K</ConsumableLabelCode>"
        "</ConsumableInfo></ConsumableConfigDyn>"
    )

    assert parse_consumables(config, None)["K"].previous_cartridge is None


@pytest.mark.parametrize(
    ("element", "expected"),
    [
        pytest.param(
            "<GenuineHPSuppliesOnly>enabled</GenuineHPSuppliesOnly>",
            True,
            id="enabled",
        ),
        pytest.param(
            "<GenuineHPSuppliesOnly>disabled</GenuineHPSuppliesOnly>",
            False,
            id="disabled",
        ),
        pytest.param(
            "<GenuineHPSuppliesOnly>unknown</GenuineHPSuppliesOnly>",
            None,
            id="unexpected",
        ),
        pytest.param("", None, id="missing"),
    ],
)
def test_genuine_supplies_only(element: str, expected: bool | None) -> None:
    """`GenuineHPSuppliesOnly` maps to a bool, `None` when not reported."""
    config = parse_document(
        "<ConsumableConfigDyn><ProductConsumableInfo>"
        f"{element}<StoreUsageData>disabled</StoreUsageData>"
        "</ProductConsumableInfo></ConsumableConfigDyn>"
    )

    assert parse_genuine_supplies_only(config) is expected


def test_logs_sorts_events_newest_first() -> None:
    """Events are returned by descending sequence number, whatever the order."""
    document = parse_document(
        "<ProductLogsDyn><EventLog>"
        "<Event><SequenceNumber>1</SequenceNumber><EventCode>13.A</EventCode></Event>"
        "<Event><SequenceNumber>3</SequenceNumber><EventCode>13.C</EventCode></Event>"
        "<Event><SequenceNumber>2</SequenceNumber><EventCode>13.B</EventCode></Event>"
        "</EventLog></ProductLogsDyn>"
    )

    assert [event.event_code for event in parse_logs(document).events] == [
        "13.C",
        "13.B",
        "13.A",
    ]


def test_logs_single_event_and_job() -> None:
    """A lone `Event`/`JobEntry` (not a repeated element) is still a list item."""
    document = parse_document(
        "<ProductLogsDyn>"
        "<EventLog><Event><SequenceNumber>5</SequenceNumber>"
        "<EventCode>13.B2</EventCode><TotalImpressions>42</TotalImpressions>"
        "</Event></EventLog>"
        "<ColorUsageJobLog><JobList><JobEntry>"
        "<DriverJobName>report.pdf</DriverJobName>"
        "</JobEntry></JobList></ColorUsageJobLog>"
        "</ProductLogsDyn>"
    )

    logs = parse_logs(document)

    assert logs.events == [
        HpLogEvent(sequence_number=5, event_code="13.B2", total_impressions=42)
    ]
    assert [job.name for job in logs.jobs] == ["report.pdf"]


def test_logs_empty_document() -> None:
    """A `ProductLogsDyn` document without logs yields empty logs."""
    logs = parse_logs(parse_document("<ProductLogsDyn/>"))

    assert logs.events == []
    assert logs.error_log is None
    assert logs.jobs == []


def test_consumables_merges_config_only_entry() -> None:
    """A consumable reported only by the config endpoint is still returned."""
    config = parse_document(
        "<ConsumableConfigDyn>"
        "<ConsumableInfo><ConsumableLabelCode>K</ConsumableLabelCode></ConsumableInfo>"
        "</ConsumableConfigDyn>"
    )

    consumables = parse_consumables(config, None)

    assert list(consumables) == ["K"]
    assert consumables["K"].marker_color is None


def test_consumables_merges_usage_only_entry() -> None:
    """A consumable reported only by the usage endpoint is still returned."""
    usage = parse_document(
        "<ProductUsageDyn><ConsumableSubunit>"
        "<Consumable><MarkerColor>Black</MarkerColor></Consumable>"
        "</ConsumableSubunit></ProductUsageDyn>"
    )

    consumables = parse_consumables(None, usage)

    assert list(consumables) == ["K"]
    assert consumables["K"].consumable_type is None


def test_consumables_falls_back_to_raw_marker_color_when_unmapped() -> None:
    """An unrecognized marker color is kept as-is instead of dropped."""
    usage = parse_document(
        "<ProductUsageDyn><ConsumableSubunit>"
        "<Consumable><MarkerColor>LightCyan</MarkerColor></Consumable>"
        "</ConsumableSubunit></ProductUsageDyn>"
    )

    consumables = parse_consumables(None, usage)

    assert list(consumables) == ["LightCyan"]


def test_consumables_with_no_documents_is_empty() -> None:
    """Both consumable endpoints missing yields an empty mapping, not an error."""
    assert parse_consumables(None, None) == {}


def test_consumables_skips_usage_item_without_marker_color() -> None:
    """A usage entry with no marker color has no way to identify it, and is skipped."""
    usage = parse_document(
        "<ProductUsageDyn><ConsumableSubunit>"
        "<Consumable><ConsumableState>ok</ConsumableState></Consumable>"
        "</ConsumableSubunit></ProductUsageDyn>"
    )

    assert parse_consumables(None, usage) == {}


def test_consumables_skips_config_item_without_label_code() -> None:
    """A config entry with no label code has no way to identify it, and is skipped."""
    config = parse_document(
        "<ConsumableConfigDyn>"
        "<ConsumableInfo><ConsumableTypeEnum>ink</ConsumableTypeEnum></ConsumableInfo>"
        "</ConsumableConfigDyn>"
    )

    assert parse_consumables(config, None) == {}


def test_consumables_skips_non_dict_config_entries() -> None:
    """A malformed, non-object `ConsumableInfo` entry is skipped, not raised."""
    config = {"ConsumableConfigDyn": {"ConsumableInfo": ["not-an-object"]}}

    assert parse_consumables(config, None) == {}


def test_adapters_returns_empty_list_when_section_is_absent() -> None:
    """An `Adapters` document without any `Adapter` element yields `[]`."""
    document = parse_document("<Adapters/>")

    assert parse_adapters(document) == []


@pytest.mark.parametrize(
    ("ssid_prefix_element", "expected"),
    [
        pytest.param(
            "<SSIDPrefix>4449524543542d42332d485020</SSIDPrefix>",
            "DIRECT-B3-HP",
            id="hex",
        ),
        pytest.param("<SSIDPrefix>DIRECT-9020</SSIDPrefix>", "DIRECT-9020", id="plain"),
        pytest.param("<SSIDPrefix>00ff</SSIDPrefix>", "00ff", id="hex-not-printable"),
        pytest.param("", None, id="missing"),
    ],
)
def test_wifi_ssid_prefix_decoding(
    ssid_prefix_element: str, expected: str | None
) -> None:
    """A hex-encoded SSID prefix is decoded; anything else is kept as-is."""
    document = parse_document(
        "<NetAppsSecureDyn><WirelessDirectConfig>"
        f"{ssid_prefix_element}<ConnectionMethod>auto</ConnectionMethod>"
        "</WirelessDirectConfig></NetAppsSecureDyn>"
    )

    assert parse_wifi(document).ssid_prefix == expected


def test_eprint_reads_printer_id() -> None:
    """`PrinterID` is read when present; no captured model reports it yet."""
    document = parse_document(
        "<ePrintConfigDyn><PrinterID>ABC123</PrinterID></ePrintConfigDyn>"
    )

    assert parse_eprint(document).printer_id == "ABC123"


def test_text_unwraps_hash_text_from_attributed_element() -> None:
    """A `{"@PEID": ..., "#text": ...}` shape resolves to the text value."""
    assert text({"Value": {"@PEID": "1", "#text": "42"}}, "Value") == "42"


def test_text_returns_none_for_blank_string() -> None:
    """Whitespace-only text resolves to `None`, not an empty string."""
    assert text({"Value": "   "}, "Value") is None


def test_integer_returns_none_for_non_numeric_text() -> None:
    """Non-numeric text does not raise; it resolves to `None`."""
    assert integer({"Value": "not-a-number"}, "Value") is None


def test_number_returns_none_for_non_numeric_text() -> None:
    """Non-numeric text does not raise; it resolves to `None`."""
    assert number({"Value": "not-a-number"}, "Value") is None


def test_number_parses_float_text() -> None:
    """A decimal value parses to a float."""
    assert number({"Value": "3.5"}, "Value") == pytest.approx(3.5)


def test_boolean_is_case_insensitive() -> None:
    """Matching against `true_values` ignores case."""
    assert boolean({"Value": "TRUE"}, "Value", ("true",)) is True


def test_boolean_returns_false_for_non_matching_value() -> None:
    """A value not present in `true_values` resolves to `False`."""
    assert boolean({"Value": "false"}, "Value", ("true",)) is False


def test_boolean_returns_none_when_missing() -> None:
    """A missing value resolves to `None`, not `False`."""
    assert boolean({}, "Value", ("true",)) is None


def test_timestamp_returns_none_for_invalid_format() -> None:
    """An unparsable timestamp does not raise; it resolves to `None`."""
    assert timestamp({"Value": "not-a-date"}, "Value") is None
