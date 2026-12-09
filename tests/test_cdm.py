# Copyright 2026 Simone Chemelli and contributors
# SPDX-License-Identifier: Apache-2.0

"""Targeted tests for the JSON CDM fallback (newer HP firmware without /DevMgmt).

The CDM fixture under `tests/fixtures/hp_color_laserjet_pro_mfp_3302/` is
covered by the fixture-driven parser and `update()` suites; these tests add
protocol detection, error handling and edge cases those suites cannot reach.
"""

from __future__ import annotations

import asyncio
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from aiohttp import ClientTimeout

from aiohpprinter.exceptions import (
    HpPrinterError,
    HpPrinterHttpError,
    HpPrinterTimeoutError,
    HpPrinterUnsupportedError,
)
from aiohpprinter.models import HpPrinterData
from aiohpprinter.parsers import (
    parse_cdm_consumables,
    parse_cdm_device,
    parse_cdm_status,
)
from aiohpprinter.parsers.common import integer, number, text
from tests.conftest import (
    RouteResponse,
    fixture_routes,
    load_document,
    load_expected,
    to_json_safe,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from aiohpprinter.client import HpPrinter

    MakePrinter = Callable[..., Awaitable[HpPrinter]]

CDM_FIXTURE = Path(__file__).parent / "fixtures" / "hp_color_laserjet_pro_mfp_3302"
XML_FIXTURE = Path(__file__).parent / "fixtures" / "hp_officejet_pro_9022e"
IO_CONFIG_FIXTURE = Path(__file__).parent / "fixtures" / "hp_color_laserjet_mfp_m476dw"

PRODUCT_CONFIG = "/DevMgmt/ProductConfigDyn.xml"
PRODUCT_STATUS = "/DevMgmt/ProductStatusDyn.xml"
CONSUMABLE_CONFIG = "/DevMgmt/ConsumableConfigDyn.xml"
CDM_IDENTITY = "/cdm/system/v1/identity"
CDM_STATUS = "/cdm/system/v1/status"

NOT_FOUND = RouteResponse(status=404)
SERVER_ERROR = RouteResponse(status=500)


def _cdm_routes(**overrides: RouteResponse) -> dict[str, RouteResponse]:
    """Serve the CDM fixture; every `/DevMgmt` endpoint answers 404."""
    return (
        dict.fromkeys(fixture_routes(XML_FIXTURE), NOT_FOUND)
        | fixture_routes(CDM_FIXTURE)
        | overrides
    )


def _expected(key: str) -> Any:  # noqa: ANN401
    return load_expected(CDM_FIXTURE)[key]


#: The XML-only endpoints, served with real XML so that a request to one of
#: them on a CDM printer would succeed instead of raising.
XML_ONLY_ROUTES = {
    path: route
    for fixture in (XML_FIXTURE, IO_CONFIG_FIXTURE)
    for path, route in fixture_routes(fixture).items()
    if path
    in {
        "/IoMgmt/Adapters",
        "/ePrint/ePrintConfigDyn.xml",
        "/DevMgmt/NetAppsSecureDyn.xml",
        "/DevMgmt/IOConfigDyn.xml",
        "/DevMgmt/ProductLogsDyn.xml",
    }
}
XML_ONLY_METHODS = ["adapters", "eprint", "wifi", "io_config", "logs"]


async def test_device_detects_cdm_through_status(
    make_printer: MakePrinter, server_requests: list[str]
) -> None:
    """`device()` alone (as the HA config flow calls it) detects CDM.

    Its XML endpoint answers 404, so the status endpoint is checked, which
    finds a CDM printer; the identity is then read from CDM.
    """
    printer = await make_printer(_cdm_routes())

    assert to_json_safe(await printer.device()) == _expected("device")
    assert server_requests == [PRODUCT_CONFIG, PRODUCT_STATUS, CDM_STATUS, CDM_IDENTITY]

    server_requests.clear()
    assert to_json_safe(await printer.status()) == _expected("status")
    assert server_requests == [CDM_STATUS]


async def test_consumables_fall_back_to_cdm_before_detection(
    make_printer: MakePrinter,
) -> None:
    """`consumables()` as the first call still falls back to CDM."""
    printer = await make_printer(_cdm_routes())

    assert to_json_safe(await printer.consumables()) == _expected("consumables")


@pytest.mark.parametrize(
    "method_name", ["printer_usage", "scanner_usage", "copy_usage", "fax_usage"]
)
async def test_usage_methods_fall_back_to_cdm(
    make_printer: MakePrinter, method_name: str
) -> None:
    """Each usage accessor fetches `lifetimeCounters` on a CDM printer."""
    printer = await make_printer(_cdm_routes())
    method: Callable[[], Awaitable[object]] = getattr(printer, method_name)

    assert to_json_safe(await method()) == _expected(method_name)


@pytest.mark.parametrize(
    "method_name", ["printer_usage", "scanner_usage", "copy_usage", "fax_usage"]
)
async def test_usage_methods_reuse_supplied_cdm_document(
    make_printer: MakePrinter, method_name: str
) -> None:
    """After detection, a supplied `lifetimeCounters` document is parsed as CDM."""
    printer = await make_printer(_cdm_routes())
    await printer.status()
    document = load_document(CDM_FIXTURE, "cdm_deviceUsage_lifetimeCounters.json")
    assert document is not None
    method: Callable[[dict[str, Any]], Awaitable[object]] = getattr(
        printer, method_name
    )

    assert to_json_safe(await method(document)) == _expected(method_name)


async def test_scan_usage_unsupported_on_cdm(make_printer: MakePrinter) -> None:
    """The CDM API has no scan application counters."""
    printer = await make_printer(_cdm_routes())

    with pytest.raises(HpPrinterUnsupportedError):
        await printer.scan_usage()


async def test_scan_usage_unsupported_on_cdm_with_supplied_document(
    make_printer: MakePrinter,
) -> None:
    """A supplied document does not make scan counters appear on CDM."""
    printer = await make_printer(_cdm_routes())
    await printer.status()
    document = load_document(CDM_FIXTURE, "cdm_deviceUsage_lifetimeCounters.json")
    assert document is not None

    with pytest.raises(HpPrinterUnsupportedError):
        await printer.scan_usage(document)


@pytest.mark.parametrize("method_name", XML_ONLY_METHODS)
async def test_xml_only_methods_unsupported_on_cdm(
    make_printer: MakePrinter, server_requests: list[str], method_name: str
) -> None:
    """Once CDM is detected, XML-only methods raise without a request.

    Their XML endpoints answer with real data here, so a request would
    succeed: the error and the empty request log prove none was made.
    """
    assert len(XML_ONLY_ROUTES) == len(XML_ONLY_METHODS)
    printer = await make_printer(_cdm_routes() | XML_ONLY_ROUTES)
    await printer.status()
    server_requests.clear()
    method: Callable[[], Awaitable[object]] = getattr(printer, method_name)

    with pytest.raises(HpPrinterUnsupportedError):
        await method()

    assert server_requests == []


@pytest.mark.parametrize(
    ("method_name", "xml_endpoint"),
    [
        ("adapters", "/IoMgmt/Adapters"),
        ("eprint", "/ePrint/ePrintConfigDyn.xml"),
        ("wifi", "/DevMgmt/NetAppsSecureDyn.xml"),
        ("io_config", "/DevMgmt/IOConfigDyn.xml"),
        ("logs", "/DevMgmt/ProductLogsDyn.xml"),
    ],
)
async def test_xml_only_method_unsupported_after_404_before_detection(
    make_printer: MakePrinter,
    server_requests: list[str],
    method_name: str,
    xml_endpoint: str,
) -> None:
    """Before detection, an XML-only 404 on a CDM printer ends as unsupported.

    The XML endpoint is tried first, its 404 triggers the status check,
    which finds CDM; there is no CDM endpoint to request after that.
    """
    printer = await make_printer(_cdm_routes())
    method: Callable[[], Awaitable[object]] = getattr(printer, method_name)

    with pytest.raises(HpPrinterUnsupportedError):
        await method()

    assert server_requests == [xml_endpoint, PRODUCT_STATUS, CDM_STATUS]


async def test_update_cdm_skips_xml_only_endpoints(
    make_printer: MakePrinter, server_requests: list[str]
) -> None:
    """`update()` on a CDM printer leaves XML-only fields at their defaults.

    Their XML endpoints answer with real data here, so the defaults and the
    request log prove they were not requested.
    """
    printer = await make_printer(_cdm_routes() | XML_ONLY_ROUTES)
    data = await printer.update()

    assert data.online is True
    assert data.adapters == []
    assert data.eprint is None
    assert data.wifi is None
    assert data.io_config is None
    assert data.logs is None
    assert not set(server_requests) & set(XML_ONLY_ROUTES)


async def test_no_status_request_when_xml_call_succeeds(
    make_printer: MakePrinter, server_requests: list[str]
) -> None:
    """On an XML printer, `device()` costs one request, not a status check too."""
    printer = await make_printer(fixture_routes(XML_FIXTURE))

    assert to_json_safe(await printer.device()) == load_expected(XML_FIXTURE)["device"]
    assert server_requests == [PRODUCT_CONFIG]


async def test_failing_status_endpoint_is_not_requested_by_other_methods(
    make_printer: MakePrinter, server_requests: list[str]
) -> None:
    """A method whose XML endpoint answers never touches the status endpoint."""
    printer = await make_printer(
        fixture_routes(XML_FIXTURE) | {PRODUCT_STATUS: SERVER_ERROR}
    )

    await printer.device()
    await printer.device()

    assert server_requests == [PRODUCT_CONFIG, PRODUCT_CONFIG]


async def test_failed_status_check_is_not_repeated_after_each_404(
    make_printer: MakePrinter, server_requests: list[str]
) -> None:
    """A status check that failed after a 404 is not repeated on every call.

    `/IoMgmt/Adapters` answers 404 and the status endpoint 500: the first
    call checks the status once, later calls only request their own
    endpoint. `status()` itself still asks again, so the protocol can be
    detected once the status endpoint recovers.
    """
    xml_status = RouteResponse(status=HTTPStatus.INTERNAL_SERVER_ERROR)
    printer = await make_printer(
        fixture_routes(CDM_FIXTURE)
        | {"/IoMgmt/Adapters": NOT_FOUND, PRODUCT_STATUS: xml_status}
    )

    for _ in range(3):
        with pytest.raises(HpPrinterHttpError):
            await printer.adapters()

    assert server_requests == [
        "/IoMgmt/Adapters",
        PRODUCT_STATUS,
        "/IoMgmt/Adapters",
        "/IoMgmt/Adapters",
    ]

    # Once the XML status endpoint answers 404, `status()` finds CDM.
    xml_status.status = HTTPStatus.NOT_FOUND
    server_requests.clear()
    assert to_json_safe(await printer.status()) == _expected("status")
    with pytest.raises(HpPrinterUnsupportedError):
        await printer.adapters()
    assert server_requests == [PRODUCT_STATUS, CDM_STATUS]


async def test_concurrent_calls_detect_the_protocol_once(
    make_printer: MakePrinter, server_requests: list[str]
) -> None:
    """Calls started together on a fresh client share one detection.

    Both XML endpoints answer 404 at once while the status check is slowed
    down, so the second call is still waiting when the first one detects
    CDM: it must reuse that result instead of checking the status again.
    """
    xml_status = RouteResponse(status=HTTPStatus.NOT_FOUND, delay=0.1)
    printer = await make_printer(_cdm_routes(**{PRODUCT_STATUS: xml_status}))

    device, consumables = await asyncio.gather(printer.device(), printer.consumables())

    assert to_json_safe(device) == _expected("device")
    assert to_json_safe(consumables) == _expected("consumables")
    assert server_requests.count(PRODUCT_STATUS) == 1
    assert server_requests.count(CDM_STATUS) == 1


async def test_unreachable_printer_is_not_requested_twice(
    make_printer: MakePrinter, server_requests: list[str]
) -> None:
    """A timeout on the method's own endpoint is raised after one request."""
    printer = await make_printer(
        fixture_routes(XML_FIXTURE) | {PRODUCT_CONFIG: RouteResponse(delay=1.0)},
        client_timeout=ClientTimeout(total=0.1),
    )

    with pytest.raises(HpPrinterTimeoutError, match="ProductConfigDyn"):
        await printer.device()

    assert server_requests == [PRODUCT_CONFIG]


async def test_missing_optional_xml_endpoint_does_not_switch_to_cdm(
    make_printer: MakePrinter, server_requests: list[str]
) -> None:
    """A printer serving both APIs stays on XML when an optional endpoint 404s.

    `device()` is the first call and its XML endpoint is missing, while the
    CDM identity endpoint answers: the status check finds XML, so the 404 is
    raised, and later calls neither check the status again nor use CDM.
    """
    printer = await make_printer(
        fixture_routes(XML_FIXTURE)
        | {PRODUCT_CONFIG: NOT_FOUND}
        | fixture_routes(CDM_FIXTURE)
    )

    with pytest.raises(HpPrinterHttpError) as err:
        await printer.device()

    assert err.value.status == HTTPStatus.NOT_FOUND
    assert server_requests == [PRODUCT_CONFIG, PRODUCT_STATUS]

    server_requests.clear()
    with pytest.raises(HpPrinterHttpError):
        await printer.device()
    assert server_requests == [PRODUCT_CONFIG]
    assert (
        to_json_safe(await printer.consumables())
        == load_expected(XML_FIXTURE)["consumables"]
    )


async def test_http_error_from_status_check_keeps_the_404(
    make_printer: MakePrinter, server_requests: list[str]
) -> None:
    """If the status check after a 404 fails too, the 404 is raised.

    The status error stays attached as context, and nothing is switched.
    """
    printer = await make_printer(
        fixture_routes(CDM_FIXTURE)
        | {PRODUCT_CONFIG: NOT_FOUND, PRODUCT_STATUS: SERVER_ERROR}
    )

    with pytest.raises(HpPrinterHttpError, match="ProductConfigDyn") as err:
        await printer.device()

    assert err.value.status == HTTPStatus.NOT_FOUND
    assert isinstance(err.value.__context__, HpPrinterHttpError)
    assert err.value.__context__.status == HTTPStatus.INTERNAL_SERVER_ERROR
    assert server_requests == [PRODUCT_CONFIG, PRODUCT_STATUS]


@pytest.mark.parametrize(
    "start_on_cdm", [False, True], ids=["xml-to-cdm", "cdm-to-xml"]
)
async def test_status_switches_protocol_on_404(
    make_printer: MakePrinter, server_requests: list[str], start_on_cdm: bool
) -> None:
    """A firmware change is picked up without a reload.

    A 404 from the current status endpoint switches to the other protocol,
    and later calls use it.
    """
    xml_status = fixture_routes(XML_FIXTURE)[PRODUCT_STATUS]
    cdm_status = fixture_routes(CDM_FIXTURE)[CDM_STATUS]
    (xml_status if start_on_cdm else cdm_status).status = HTTPStatus.NOT_FOUND
    printer = await make_printer(
        fixture_routes(XML_FIXTURE)
        | fixture_routes(CDM_FIXTURE)
        | {PRODUCT_STATUS: xml_status, CDM_STATUS: cdm_status}
    )
    xml_expected = load_expected(XML_FIXTURE)
    before, after = (
        (_expected("status"), xml_expected["status"])
        if start_on_cdm
        else (xml_expected["status"], _expected("status"))
    )
    assert to_json_safe(await printer.status()) == before

    # The firmware changes protocol.
    xml_status.status, cdm_status.status = (
        (HTTPStatus.OK, HTTPStatus.NOT_FOUND)
        if start_on_cdm
        else (HTTPStatus.NOT_FOUND, HTTPStatus.OK)
    )
    server_requests.clear()

    assert to_json_safe(await printer.status()) == after
    old, new = (
        (CDM_STATUS, PRODUCT_STATUS)
        if start_on_cdm
        else (
            PRODUCT_STATUS,
            CDM_STATUS,
        )
    )
    assert server_requests == [old, new]

    server_requests.clear()
    device = to_json_safe(await printer.device())
    assert device == (xml_expected["device"] if start_on_cdm else _expected("device"))
    assert server_requests == [PRODUCT_CONFIG if start_on_cdm else CDM_IDENTITY]


@pytest.mark.parametrize("start_on_cdm", [False, True], ids=["xml", "cdm"])
async def test_status_500_does_not_switch_protocol(
    make_printer: MakePrinter, server_requests: list[str], start_on_cdm: bool
) -> None:
    """A non-404 error from the current status endpoint is raised as is.

    The other protocol's status endpoint answers here, so trying it would
    succeed: the 500 and the request log prove no switch was attempted.
    """
    xml_status = fixture_routes(XML_FIXTURE)[PRODUCT_STATUS]
    cdm_status = fixture_routes(CDM_FIXTURE)[CDM_STATUS]
    if start_on_cdm:
        xml_status.status = HTTPStatus.NOT_FOUND
    printer = await make_printer(
        fixture_routes(XML_FIXTURE)
        | fixture_routes(CDM_FIXTURE)
        | {PRODUCT_STATUS: xml_status, CDM_STATUS: cdm_status}
    )
    await printer.status()

    current = cdm_status if start_on_cdm else xml_status
    current.status = HTTPStatus.INTERNAL_SERVER_ERROR
    xml_status.status = HTTPStatus.OK if start_on_cdm else xml_status.status
    server_requests.clear()

    with pytest.raises(HpPrinterHttpError) as err:
        await printer.status()

    assert err.value.status == HTTPStatus.INTERNAL_SERVER_ERROR
    assert server_requests == [CDM_STATUS if start_on_cdm else PRODUCT_STATUS]

    # The protocol is unchanged: the next call still uses it.
    current.status = HTTPStatus.OK
    server_requests.clear()
    await printer.status()
    assert server_requests == [CDM_STATUS if start_on_cdm else PRODUCT_STATUS]


async def test_non_404_status_error_is_not_retried_on_cdm(
    make_printer: MakePrinter, server_requests: list[str]
) -> None:
    """Before detection too, only a 404 makes the status call try CDM."""
    printer = await make_printer(_cdm_routes(**{PRODUCT_STATUS: SERVER_ERROR}))

    with pytest.raises(HpPrinterHttpError) as err:
        await printer.status()

    assert err.value.status == HTTPStatus.INTERNAL_SERVER_ERROR
    assert server_requests == [PRODUCT_STATUS]


async def test_failed_cdm_fallback_raises_the_cdm_error_from_the_xml_one(
    make_printer: MakePrinter,
) -> None:
    """With neither status endpoint, the CDM error is raised from the XML one."""
    printer = await make_printer({PRODUCT_STATUS: NOT_FOUND})

    with pytest.raises(HpPrinterHttpError, match="cdm/system/v1/status") as err:
        await printer.status()

    assert isinstance(err.value.__cause__, HpPrinterHttpError)
    assert "ProductStatusDyn" in str(err.value.__cause__)


async def test_update_offline_when_neither_protocol_answers(
    make_printer: MakePrinter,
) -> None:
    """Without XML and CDM status the printer is reported offline."""
    printer = await make_printer({PRODUCT_STATUS: NOT_FOUND})

    assert await printer.update() == HpPrinterData(online=False)


async def test_update_cdm_tolerates_missing_optional_endpoints(
    make_printer: MakePrinter,
) -> None:
    """A CDM printer answering only its status still completes `update()`."""
    printer = await make_printer(
        {
            PRODUCT_STATUS: NOT_FOUND,
            CDM_STATUS: fixture_routes(CDM_FIXTURE)[CDM_STATUS],
        }
    )
    data = await printer.update()

    assert data.online is True
    assert to_json_safe(data.status) == _expected("status")
    assert data.device is None
    assert data.consumables == {}
    assert data.genuine_supplies_only is None
    assert data.printer_usage is None
    assert data.scan_usage is None
    assert data.adapters == []


async def test_update_cdm_leaves_scan_usage_unset(make_printer: MakePrinter) -> None:
    """`update()` on a CDM printer has no scan application counters."""
    printer = await make_printer(_cdm_routes())
    data = await printer.update()

    assert data.printer_usage is not None
    assert data.scan_usage is None
    assert data.genuine_supplies_only is None


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        pytest.param({"status": "ready"}, "ready", id="ready"),
        pytest.param({}, None, id="missing"),
    ],
)
def test_parse_cdm_status(document: dict[str, Any], expected: str | None) -> None:
    """CDM status values are lowercased; a missing one stays unknown."""
    assert parse_cdm_status(document).device_status == expected


@pytest.mark.parametrize(
    ("date_code", "expected_year"),
    [
        pytest.param("202606111700", 2026, id="valid"),
        pytest.param("not-a-date", None, id="invalid"),
        pytest.param(None, None, id="missing"),
    ],
)
def test_parse_cdm_device_firmware_date(
    date_code: str | None, expected_year: int | None
) -> None:
    """`firmwareDateCode` is parsed as UTC, anything unparsable is `None`."""
    document = {"firmwareDateCode": date_code} if date_code else {}
    firmware_date = parse_cdm_device(document).firmware_date

    assert (firmware_date.year if firmware_date else None) == expected_year


def test_parse_cdm_device_falls_back_to_base_model_name() -> None:
    """Without `makeAndModel.name`, the base model name is used."""
    document = {"makeAndModel": {"base": "HP Color LaserJet Pro MFP 3302"}}

    assert parse_cdm_device(document).make_and_model == "HP Color LaserJet Pro MFP 3302"


def test_parse_cdm_consumables_filters_supplies() -> None:
    """Only ink/toner supplies with a color code become consumables."""
    document = {
        "suppliesList": [
            "not-a-supply",
            {"supplyType": "tonerCartridge", "supplyColorCode": "K"},
            {"supplyType": "inkCartridge", "supplyColorCode": "CMY"},
            {"supplyType": "tonerCartridge"},
            {"supplyType": "imagingDrum", "supplyColorCode": "K"},
            {"supplyType": "tonerCollectionUnit", "supplyColorCode": "X"},
        ]
    }

    assert list(parse_cdm_consumables(document)) == ["CMY", "K"]


def test_parse_cdm_consumables_without_supplies_list() -> None:
    """A document without `suppliesList` yields no consumables."""
    assert parse_cdm_consumables({}) == {}


@pytest.mark.parametrize(
    ("value", "expected_text", "expected_integer", "expected_number"),
    [
        pytest.param(600, "600", 600, 600.0, id="json-int"),
        pytest.param(2.5, "2.5", None, 2.5, id="json-float"),
        pytest.param(True, None, None, None, id="json-bool"),
        pytest.param(" 42 ", "42", 42, 42.0, id="string"),
    ],
)
def test_common_helpers_accept_json_numbers(
    value: object,
    expected_text: str | None,
    expected_integer: int | None,
    expected_number: float | None,
) -> None:
    """The shared helpers read JSON numbers but never booleans."""
    document = {"value": value}

    assert text(document, "value") == expected_text
    assert integer(document, "value") == expected_integer
    assert number(document, "value") == expected_number


async def test_home_assistant_flow_on_cdm_printer(make_printer: MakePrinter) -> None:
    """The calls Home Assistant's `hp_printer` integration makes all succeed.

    Its config flow calls `device()` then `status()`, its coordinator only
    `update()`; none of them may raise on a CDM printer, even though
    `scan_usage()` would (it is a `HpPrinterError`, which the config flow
    catches).
    """
    printer = await make_printer(_cdm_routes())

    device = await printer.device()
    await printer.status()
    data = await printer.update()

    assert data.online is True
    assert data.device is not None
    assert data.device.serial_number == device.serial_number
    assert data.scan_usage is None
    assert issubclass(HpPrinterUnsupportedError, HpPrinterError)
