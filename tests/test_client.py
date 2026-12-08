# Copyright 2026 Simone Chemelli and contributors
# SPDX-License-Identifier: Apache-2.0

"""Tests for `HpPrinter`: HTTP handling and `update()`.

HTTP responses are served by a real local server (`make_printer`, see
`conftest.py`) rather than a transport-level mock, so these tests exercise
the client's actual request/response handling end to end: HTTP response ->
client -> parser -> model.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from aiohttp import ClientTimeout

from aiohpprinter.client import HpPrinter
from aiohpprinter.exceptions import (
    HpPrinterConnectionError,
    HpPrinterHttpError,
    HpPrinterParseError,
    HpPrinterSslError,
    HpPrinterTimeoutError,
)
from aiohpprinter.models import HpAdapter, HpPrinterData
from aiohpprinter.xml import parse_document
from tests.conftest import (
    CA_CERT,
    CDM_MARKER_FILENAME,
    RouteResponse,
    discover_fixtures,
    fixture_routes,
    load_expected,
    load_xml,
    to_json_safe,
)

if TYPE_CHECKING:
    import ssl
    from collections.abc import Awaitable, Callable

    from aiohttp import ClientSession
    from aiohttp.test_utils import TestServer

    MakePrinter = Callable[..., Awaitable[HpPrinter]]
    MakeServer = Callable[..., Awaitable[TestServer]]
    MakeSession = Callable[[Path | None], ClientSession]

FULL_FIXTURE = Path(__file__).parent / "fixtures" / "hp_officejet_pro_9022e"
IO_CONFIG_FIXTURE = Path(__file__).parent / "fixtures" / "hp_color_laserjet_mfp_m476dw"
STATUS_ENDPOINT = "/DevMgmt/ProductStatusDyn.xml"

#: The endpoints every model answers; the rest are optional.
REQUIRED_ENDPOINTS = ("/DevMgmt/ProductStatusDyn.xml", "/DevMgmt/ProductConfigDyn.xml")

#: `update()` needs the status endpoint (XML or CDM) to report the printer
#: online; every captured fixture has it, partial ones like a lone
#: `ProductUsageDyn.xml` are only covered by the parser suite.
UPDATE_FIXTURE_DIRS = [
    fixture_dir
    for fixture_dir in discover_fixtures()
    if (fixture_dir / "ProductStatusDyn.xml").exists()
    or (fixture_dir / CDM_MARKER_FILENAME).exists()
]


async def test_device_success(make_printer: MakePrinter) -> None:
    """`device()` fetches and parses `ProductConfigDyn.xml`."""
    xml = load_xml(FULL_FIXTURE, "ProductConfigDyn.xml")
    assert xml is not None
    printer = await make_printer(
        {"/DevMgmt/ProductConfigDyn.xml": RouteResponse(body=xml)}
    )
    device = await printer.device()

    assert to_json_safe(device) == load_expected(FULL_FIXTURE)["device"]


async def test_consumables_success(make_printer: MakePrinter) -> None:
    """`consumables()` merges the config and usage endpoints."""
    config_xml = load_xml(FULL_FIXTURE, "ConsumableConfigDyn.xml")
    usage_xml = load_xml(FULL_FIXTURE, "ProductUsageDyn.xml")
    assert config_xml is not None
    assert usage_xml is not None
    printer = await make_printer(
        {
            "/DevMgmt/ConsumableConfigDyn.xml": RouteResponse(body=config_xml),
            "/DevMgmt/ProductUsageDyn.xml": RouteResponse(body=usage_xml),
        }
    )
    consumables = await printer.consumables()

    assert to_json_safe(consumables) == load_expected(FULL_FIXTURE)["consumables"]


@pytest.mark.parametrize(
    "method_name",
    ["printer_usage", "scanner_usage", "scan_usage", "copy_usage", "fax_usage"],
)
async def test_usage_methods_reuse_supplied_document(
    make_printer: MakePrinter, method_name: str
) -> None:
    """Passing a pre-fetched document skips the HTTP request entirely."""
    usage_xml = load_xml(FULL_FIXTURE, "ProductUsageDyn.xml")
    assert usage_xml is not None
    document = parse_document(usage_xml)
    # No routes registered: any request attempt would fail to connect.
    printer = await make_printer({})
    method: Callable[[dict[str, Any]], Awaitable[object]] = getattr(
        printer, method_name
    )
    usage = await method(document)

    assert to_json_safe(usage) == load_expected(FULL_FIXTURE)[method_name]


@pytest.mark.parametrize(
    "method_name",
    ["printer_usage", "scanner_usage", "scan_usage", "copy_usage", "fax_usage"],
)
async def test_usage_methods_fetch_live_when_no_document_given(
    make_printer: MakePrinter, method_name: str
) -> None:
    """Each usage accessor fetches `ProductUsageDyn.xml` itself by default."""
    usage_xml = load_xml(FULL_FIXTURE, "ProductUsageDyn.xml")
    assert usage_xml is not None
    printer = await make_printer(
        {"/DevMgmt/ProductUsageDyn.xml": RouteResponse(body=usage_xml)}
    )
    method: Callable[[], Awaitable[object]] = getattr(printer, method_name)
    result = await method()

    assert to_json_safe(result) == load_expected(FULL_FIXTURE)[method_name]


async def test_io_config_method(make_printer: MakePrinter) -> None:
    """`io_config()` fetches and parses its own endpoint."""
    xml = load_xml(IO_CONFIG_FIXTURE, "IOConfigDyn.xml")
    assert xml is not None
    printer = await make_printer({"/DevMgmt/IOConfigDyn.xml": RouteResponse(body=xml)})

    assert (
        to_json_safe(await printer.io_config())
        == load_expected(IO_CONFIG_FIXTURE)["io_config"]
    )


async def test_logs_method(make_printer: MakePrinter) -> None:
    """`logs()` fetches and parses its own endpoint."""
    xml = load_xml(FULL_FIXTURE, "ProductLogsDyn.xml")
    assert xml is not None
    printer = await make_printer(
        {"/DevMgmt/ProductLogsDyn.xml": RouteResponse(body=xml)}
    )

    assert to_json_safe(await printer.logs()) == load_expected(FULL_FIXTURE)["logs"]


@pytest.mark.parametrize("content_type", ["application/javascript", "application/json"])
async def test_adapters_via_json_content_type(
    make_printer: MakePrinter, content_type: str
) -> None:
    """`/IoMgmt/Adapters` may reply as JSON instead of XML on some models."""
    payload = (
        '{"Adapters": {"Adapter": [{"HardwareConfig": '
        '{"Name": "Wifi1", "DeviceConnectivityPortType": "EmbeddedWifi", '
        '"MacAddress": "7C4D8F000001", "IsConnected": "true"}}]}}'
    )
    printer = await make_printer(
        {"/IoMgmt/Adapters": RouteResponse(body=payload, content_type=content_type)}
    )
    adapters = await printer.adapters()

    assert adapters == [
        HpAdapter(
            name="Wifi1",
            connectivity_port_type="EmbeddedWifi",
            is_connected=True,
            mac_address="7C4D8F000001",
        )
    ]


async def test_request_raises_http_error_on_4xx(make_printer: MakePrinter) -> None:
    """A 4xx response raises `HpPrinterHttpError` with the status attached."""
    printer = await make_printer(
        {"/DevMgmt/ProductStatusDyn.xml": RouteResponse(status=404)}
    )
    with pytest.raises(HpPrinterHttpError) as excinfo:
        await printer.status()

    assert excinfo.value.status == 404  # noqa: PLR2004


async def test_request_raises_connection_error(mock_session: ClientSession) -> None:
    """A refused connection raises `HpPrinterConnectionError`."""
    # Nothing listens on this loopback port.
    printer = HpPrinter("127.0.0.1", session=mock_session, port=1)
    with pytest.raises(HpPrinterConnectionError):
        await printer.status()


@pytest.mark.parametrize(
    "cafile",
    [
        pytest.param(CA_CERT, id="signed"),
        pytest.param(None, id="self_signed"),
    ],
)
async def test_https_success(
    make_printer: MakePrinter,
    make_session: MakeSession,
    server_ssl_context: ssl.SSLContext,
    cafile: Path | None,
) -> None:
    """HTTPS works with a signed or a self-signed certificate."""
    xml = load_xml(FULL_FIXTURE, "ProductStatusDyn.xml")
    assert xml is not None
    printer = await make_printer(
        {STATUS_ENDPOINT: RouteResponse(body=xml)},
        session=make_session(cafile),
        ssl_context=server_ssl_context,
    )
    status = await printer.status()

    assert to_json_safe(status) == load_expected(FULL_FIXTURE)["status"]


async def test_https_to_plain_http_port_raises_ssl_error(
    mock_session: ClientSession, make_server: MakeServer
) -> None:
    """HTTPS against a port that only speaks HTTP raises `HpPrinterSslError`."""
    server = await make_server({STATUS_ENDPOINT: RouteResponse()})
    assert server.port is not None

    printer = HpPrinter(server.host, mock_session, port=server.port, ssl=True)
    with pytest.raises(HpPrinterSslError):
        await printer.status()


@pytest.mark.parametrize(
    "cafile",
    [
        pytest.param(CA_CERT, id="signed"),
        pytest.param(None, id="self_signed"),
    ],
)
async def test_http_redirect_to_https_success(
    make_printer: MakePrinter,
    make_server: MakeServer,
    make_session: MakeSession,
    server_ssl_context: ssl.SSLContext,
    cafile: Path | None,
) -> None:
    """Plain HTTP follows the printer's redirect to HTTPS, whatever its cert."""
    xml = load_xml(FULL_FIXTURE, "ProductStatusDyn.xml")
    assert xml is not None
    https_server = await make_server(
        {STATUS_ENDPOINT: RouteResponse(body=xml)}, server_ssl_context
    )
    location = str(https_server.make_url(STATUS_ENDPOINT))
    printer = await make_printer(
        {STATUS_ENDPOINT: RouteResponse(status=301, headers={"Location": location})},
        session=make_session(cafile),
    )
    status = await printer.status()

    assert to_json_safe(status) == load_expected(FULL_FIXTURE)["status"]


@pytest.mark.parametrize(
    ("port", "use_ssl", "base_url"),
    [
        pytest.param(None, False, "http://printer.local", id="http_default"),
        pytest.param(None, True, "https://printer.local", id="https_default"),
        pytest.param(8080, False, "http://printer.local:8080", id="http_custom"),
        pytest.param(8443, True, "https://printer.local:8443", id="https_custom"),
    ],
)
async def test_base_url(
    mock_session: ClientSession, port: int | None, *, use_ssl: bool, base_url: str
) -> None:
    """The port defaults to the scheme's standard one unless given."""
    printer = HpPrinter("printer.local", mock_session, port=port, ssl=use_ssl)

    assert printer.base_url == base_url


@pytest.mark.parametrize(
    "host",
    [
        pytest.param("2001:db8::1", id="unbracketed"),
        pytest.param("[2001:db8::1]", id="bracketed"),
    ],
)
async def test_base_url_ipv6(mock_session: ClientSession, host: str) -> None:
    """An IPv6 host is accepted with or without brackets."""
    printer = HpPrinter(host, mock_session, port=8080)

    assert printer.base_url == "http://[2001:db8::1]:8080"


async def test_request_raises_timeout_error(make_printer: MakePrinter) -> None:
    """A request slower than the client timeout raises `HpPrinterTimeoutError`."""
    printer = await make_printer(
        {"/DevMgmt/ProductStatusDyn.xml": RouteResponse(delay=0.2)},
        client_timeout=ClientTimeout(total=0.01),
    )
    with pytest.raises(HpPrinterTimeoutError):
        await printer.status()


async def test_request_raises_parse_error_on_malformed_body(
    make_printer: MakePrinter,
) -> None:
    """A 200 response with invalid XML raises `HpPrinterParseError`."""
    printer = await make_printer(
        {"/DevMgmt/ProductStatusDyn.xml": RouteResponse(body="<not><valid")}
    )
    with pytest.raises(HpPrinterParseError):
        await printer.status()


async def test_request_raises_parse_error_on_undecodable_body(
    make_printer: MakePrinter,
) -> None:
    """A body that cannot be decoded as its declared charset raises a parse error."""
    printer = await make_printer(
        {
            "/DevMgmt/ProductStatusDyn.xml": RouteResponse(
                raw_body=b"\xff\xfe not valid utf-8"
            )
        }
    )
    with pytest.raises(HpPrinterParseError):
        await printer.status()


async def test_is_online_true_on_success(make_printer: MakePrinter) -> None:
    """`is_online()` is `True` when the status endpoint answers normally."""
    xml = load_xml(FULL_FIXTURE, "ProductStatusDyn.xml")
    assert xml is not None
    printer = await make_printer(
        {"/DevMgmt/ProductStatusDyn.xml": RouteResponse(body=xml)}
    )
    assert await printer.is_online() is True


async def test_is_online_false_on_any_failure(mock_session: ClientSession) -> None:
    """`is_online()` collapses every failure mode to `False`, never raising."""
    printer = HpPrinter("127.0.0.1", session=mock_session, port=1)
    assert await printer.is_online() is False


async def test_update_returns_offline_without_populating_other_sections(
    make_printer: MakePrinter,
) -> None:
    """When the printer is offline, `update()` returns immediately.

    Every other endpoint here would answer successfully if requested (they
    are registered with real data), so getting `online=False` back proves
    `update()` short-circuits on the status check rather than reaching them.
    """
    printer = await make_printer(
        fixture_routes(FULL_FIXTURE)
        | {
            "/DevMgmt/ProductStatusDyn.xml": RouteResponse(status=404),
        }
    )
    data = await printer.update()

    assert data == HpPrinterData(online=False)


@pytest.mark.parametrize("fixture_dir", UPDATE_FIXTURE_DIRS, ids=lambda p: p.name)
async def test_update_fixture(make_printer: MakePrinter, fixture_dir: Path) -> None:
    """`update()` against a fixture's endpoints matches its `expected.json`.

    Endpoints the fixture has no file for answer 404, as they would on a
    model that lacks them.
    """
    printer = await make_printer(fixture_routes(fixture_dir, missing_status=404))
    data = await printer.update()

    actual = to_json_safe(data)

    assert actual["online"] is True
    for key, value in load_expected(fixture_dir).items():
        assert actual[key] == value, f"{fixture_dir.name}: {key}"


async def test_update_tolerates_missing_optional_endpoints(
    make_printer: MakePrinter,
) -> None:
    """A model lacking every optional endpoint still completes `update()`."""
    printer = await make_printer(
        {
            path: route if path in REQUIRED_ENDPOINTS else RouteResponse(status=404)
            for path, route in fixture_routes(FULL_FIXTURE).items()
        }
    )
    data = await printer.update()

    expected = load_expected(FULL_FIXTURE)

    assert data.online is True
    assert to_json_safe(data.device) == expected["device"]
    assert to_json_safe(data.status) == expected["status"]
    assert data.consumables == {}
    assert data.genuine_supplies_only is None
    assert data.printer_usage is None
    assert data.scanner_usage is None
    assert data.scan_usage is None
    assert data.copy_usage is None
    assert data.fax_usage is None
    assert data.adapters == []
    assert data.eprint is None
    assert data.wifi is None
    assert data.io_config is None
    assert data.logs is None
