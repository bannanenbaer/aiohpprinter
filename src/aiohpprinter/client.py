# Copyright 2026 Simone Chemelli and contributors
# SPDX-License-Identifier: Apache-2.0

"""Async client for an HP printer's embedded web server (EWS)."""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING

import aiohttp
from yarl import URL

from .const import (
    _LOGGER,
    DEFAULT_PORT,
    DEFAULT_SSL_PORT,
    DEFAULT_TIMEOUT,
    ENDPOINT_ADAPTERS,
    ENDPOINT_CDM_IDENTITY,
    ENDPOINT_CDM_LIFETIME_COUNTERS,
    ENDPOINT_CDM_STATUS,
    ENDPOINT_CDM_SUPPLIES,
    ENDPOINT_CONSUMABLE_CONFIG,
    ENDPOINT_EPRINT_CONFIG,
    ENDPOINT_IO_CONFIG,
    ENDPOINT_NET_APPS_SECURE,
    ENDPOINT_PRODUCT_CONFIG,
    ENDPOINT_PRODUCT_LOGS,
    ENDPOINT_PRODUCT_STATUS,
    ENDPOINT_PRODUCT_USAGE,
    JSON_CONTENT_TYPES,
)
from .exceptions import (
    HpPrinterConnectionError,
    HpPrinterError,
    HpPrinterHttpError,
    HpPrinterParseError,
    HpPrinterSslError,
    HpPrinterTimeoutError,
    HpPrinterUnsupportedError,
)
from .models import HpPrinterData
from .parsers import (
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
from .xml import parse_document, parse_json_document

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from typing import Any

    from .models import (
        HpAdapter,
        HpConsumable,
        HpCopyUsage,
        HpEPrint,
        HpFaxUsage,
        HpIOConfig,
        HpPrinterDevice,
        HpPrinterStatus,
        HpPrinterUsage,
        HpProductLogs,
        HpScannerUsage,
        HpScanUsage,
        HpWifi,
    )


class HpPrinter:
    """Async client for an HP printer's embedded web server (EWS).

    The caller owns `session`: create it, share it if you like (e.g. Home
    Assistant's shared session) and close it. `HpPrinter` never closes it.

    Transport: `ssl` selects HTTPS instead of plain HTTP, and `port`
    defaults to 443 or 80 accordingly. Redirects (e.g. from HTTP to HTTPS)
    are followed. Certificates are never verified, since most printers ship
    a self-signed one.

    Protocol: newer firmware (e.g. the HP Color LaserJet Pro MFP 3301-3304
    family) dropped the `/DevMgmt/*.xml` pages for a JSON "CDM" API. Only
    the status endpoint decides which protocol a printer speaks: when
    `/DevMgmt/ProductStatusDyn.xml` answers HTTP 404 and `/cdm/system/v1/status`
    answers instead, the printer is a CDM printer from then on. Any other
    method called before the protocol is known checks the status endpoint
    first. `device()`, `status()`, `consumables()` and the usage accessors
    work with both protocols. On a CDM printer, `scan_usage()` (CDM has no
    scan application counters) and `adapters()`, `eprint()`, `wifi()`,
    `io_config()` and `logs()` (no unauthenticated CDM counterpart) raise
    `HpPrinterUnsupportedError` without making a request.
    """

    def __init__(
        self,
        host: str,
        session: aiohttp.ClientSession,
        *,
        port: int | None = None,
        ssl: bool = False,
        timeout: aiohttp.ClientTimeout = DEFAULT_TIMEOUT,
    ) -> None:
        """Initialize the client for the printer at `host`."""
        self._base_url = URL.build(
            scheme="https" if ssl else "http",
            host=host.strip("[]"),
            port=port or (DEFAULT_SSL_PORT if ssl else DEFAULT_PORT),
        )
        self._timeout = timeout
        self._session = session
        # `None` until detected: whether the printer only speaks the JSON CDM API.
        self._cdm: bool | None = None

    @property
    def base_url(self) -> str:
        """Return the printer's EWS base URL."""
        return str(self._base_url)

    async def is_online(self) -> bool:
        """Return whether the printer currently responds to status requests.

        Any failure - offline, powered down, unreachable, or an unexpected
        response - is treated as "not online" rather than raised, since that
        is what this check exists to answer. Call :meth:`status` directly to
        distinguish those failure modes.
        """
        try:
            await self.status()
        except HpPrinterError:
            return False

        return True

    async def device(self) -> HpPrinterDevice:
        """Fetch printer identity information."""
        if await self._is_cdm():
            return parse_cdm_device(await self._request(ENDPOINT_CDM_IDENTITY))

        return parse_device(await self._request(ENDPOINT_PRODUCT_CONFIG))

    async def status(self) -> HpPrinterStatus:
        """Fetch the printer's current operational status.

        This is the one call that detects the protocol: until it is known, an
        HTTP 404 from `/DevMgmt/ProductStatusDyn.xml` is retried on the CDM
        status endpoint, and whichever answers is used from then on. If the
        CDM endpoint fails too, its error is raised from the XML one.
        """
        if self._cdm:
            return parse_cdm_status(await self._request(ENDPOINT_CDM_STATUS))

        try:
            document = await self._request(ENDPOINT_PRODUCT_STATUS)
        except HpPrinterHttpError as ex:
            if self._cdm is False or ex.status != HTTPStatus.NOT_FOUND:
                raise
            try:
                cdm_document = await self._request(ENDPOINT_CDM_STATUS)
            except HpPrinterError as cdm_ex:
                raise cdm_ex from ex
            _LOGGER.debug("%s speaks the CDM API", self._base_url)
            self._cdm = True
            return parse_cdm_status(cdm_document)

        self._cdm = False
        return parse_status(document)

    async def consumables(self) -> dict[str, HpConsumable]:
        """Fetch the merged ink/toner consumables, keyed by `consumable_id`."""
        if await self._is_cdm():
            return parse_cdm_consumables(await self._request(ENDPOINT_CDM_SUPPLIES))

        config_document = await self._request(ENDPOINT_CONSUMABLE_CONFIG)
        usage_document = await self._request(ENDPOINT_PRODUCT_USAGE)

        return parse_consumables(config_document, usage_document)

    async def printer_usage(
        self,
        document: dict[str, Any] | None = None,
    ) -> HpPrinterUsage:
        """Fetch cumulative printer engine page counters.

        `document` lets callers that already fetched the usage document
        (`ProductUsageDyn`, or `lifetimeCounters` on a CDM printer) reuse it
        instead of requesting it again. It is parsed for the protocol
        detected so far (XML until :meth:`status` found a CDM printer), and
        no request is made for it.
        """
        return await self._usage(document, parse_printer_usage, parse_cdm_printer_usage)

    async def scanner_usage(
        self,
        document: dict[str, Any] | None = None,
    ) -> HpScannerUsage:
        """Fetch cumulative scanner engine page counters.

        See :meth:`printer_usage` for the meaning of `document`.
        """
        return await self._usage(document, parse_scanner_usage, parse_cdm_scanner_usage)

    async def scan_usage(
        self,
        document: dict[str, Any] | None = None,
    ) -> HpScanUsage:
        """Fetch cumulative scan application page counters.

        See :meth:`printer_usage` for the meaning of `document`. The CDM
        API has no scan application counters, so on a CDM printer this
        raises `HpPrinterUnsupportedError`.
        """
        return await self._usage(document, parse_scan_usage, None)

    async def copy_usage(
        self,
        document: dict[str, Any] | None = None,
    ) -> HpCopyUsage:
        """Fetch cumulative copy application page counters.

        See :meth:`printer_usage` for the meaning of `document`.
        """
        return await self._usage(document, parse_copy_usage, parse_cdm_copy_usage)

    async def fax_usage(
        self,
        document: dict[str, Any] | None = None,
    ) -> HpFaxUsage:
        """Fetch cumulative fax application page counters.

        See :meth:`printer_usage` for the meaning of `document`.
        """
        return await self._usage(document, parse_fax_usage, parse_cdm_fax_usage)

    async def adapters(self) -> list[HpAdapter]:
        """Fetch the printer's network adapters."""
        document = await self._request_xml_only(ENDPOINT_ADAPTERS)

        return parse_adapters(document)

    async def eprint(self) -> HpEPrint:
        """Fetch HP ePrint cloud printing configuration."""
        document = await self._request_xml_only(ENDPOINT_EPRINT_CONFIG)

        return parse_eprint(document)

    async def wifi(self) -> HpWifi:
        """Fetch Wireless Direct configuration."""
        document = await self._request_xml_only(ENDPOINT_NET_APPS_SECURE)

        return parse_wifi(document)

    async def io_config(self) -> HpIOConfig:
        """Fetch the network adaptor configuration and statistics."""
        document = await self._request_xml_only(ENDPOINT_IO_CONFIG)

        return parse_io_config(document)

    async def logs(self) -> HpProductLogs:
        """Fetch the printer's event, error and job logs."""
        document = await self._request_xml_only(ENDPOINT_PRODUCT_LOGS)

        return parse_logs(document)

    async def update(self) -> HpPrinterData:
        """Fetch everything the printer currently supports.

        Only the status endpoint is treated as required: if the printer
        does not answer it, `update` returns immediately with
        `online=False` and every other field left at its default. Every
        other endpoint is optional - a missing or failing one leaves its
        field `None` (or an empty list) without aborting the rest of the
        update, since printer models differ in which features they expose.
        On a CDM printer, the endpoints without a CDM counterpart are not
        requested at all and their fields keep their defaults.
        """
        try:
            status = await self.status()
        except HpPrinterError:
            return HpPrinterData(online=False)

        usage_document = await self._safe(self._usage_document)

        if self._cdm:
            consumables = await self._safe(self.consumables) or {}
            genuine_supplies_only = None
        else:
            config_document = await self._safe_request(ENDPOINT_CONSUMABLE_CONFIG)
            consumables = parse_consumables(config_document, usage_document)
            genuine_supplies_only = (
                parse_genuine_supplies_only(config_document)
                if config_document is not None
                else None
            )

        return HpPrinterData(
            online=True,
            device=await self._safe(self.device),
            status=status,
            consumables=consumables,
            genuine_supplies_only=genuine_supplies_only,
            printer_usage=self._parse_usage(
                usage_document, parse_printer_usage, parse_cdm_printer_usage
            ),
            scanner_usage=self._parse_usage(
                usage_document, parse_scanner_usage, parse_cdm_scanner_usage
            ),
            scan_usage=self._parse_usage(usage_document, parse_scan_usage, None),
            copy_usage=self._parse_usage(
                usage_document, parse_copy_usage, parse_cdm_copy_usage
            ),
            fax_usage=self._parse_usage(
                usage_document, parse_fax_usage, parse_cdm_fax_usage
            ),
            adapters=await self._safe(self.adapters) or [],
            eprint=await self._safe(self.eprint),
            wifi=await self._safe(self.wifi),
            io_config=await self._safe(self.io_config),
            logs=await self._safe(self.logs),
        )

    async def _is_cdm(self) -> bool:
        """Return whether the printer speaks CDM, detecting it if unknown.

        Detection goes through :meth:`status` only. If the status endpoint
        answers with an HTTP error, the protocol stays unknown and the caller
        goes on with XML, whose own request then reports its outcome. Any
        other failure (connection, timeout, TLS) is raised right away, so an
        unreachable printer is not waited for twice.
        """
        if self._cdm is None:
            try:
                await self.status()
            except HpPrinterHttpError:
                _LOGGER.debug("Protocol of %s not detected", self._base_url)

        return self._cdm is True

    async def _request_xml_only(self, endpoint: str) -> dict[str, Any]:
        """Fetch an XML `endpoint` that has no CDM counterpart."""
        if await self._is_cdm():
            message = f"{self._base_url} speaks CDM, which has no {endpoint}"
            raise HpPrinterUnsupportedError(message)

        return await self._request(endpoint)

    async def _usage_document(self) -> dict[str, Any]:
        """Fetch the usage counters document of the printer's protocol."""
        if await self._is_cdm():
            return await self._request(ENDPOINT_CDM_LIFETIME_COUNTERS)

        return await self._request(ENDPOINT_PRODUCT_USAGE)

    async def _usage[T](
        self,
        document: dict[str, Any] | None,
        parser: Callable[[dict[str, Any]], T],
        cdm_parser: Callable[[dict[str, Any]], T] | None,
    ) -> T:
        """Parse `document` (fetched if `None`) for one usage accessor."""
        if document is None:
            if cdm_parser is None and await self._is_cdm():
                raise self._unsupported_usage_error()
            document = await self._usage_document()

        result = self._parse_usage(document, parser, cdm_parser)
        if result is None:
            raise self._unsupported_usage_error()

        return result

    def _unsupported_usage_error(self) -> HpPrinterUnsupportedError:
        """Return the error for usage counters the CDM API does not have."""
        message = f"{self._base_url} speaks CDM, which has no such usage counters"
        return HpPrinterUnsupportedError(message)

    def _parse_usage[T](
        self,
        document: dict[str, Any] | None,
        parser: Callable[[dict[str, Any]], T],
        cdm_parser: Callable[[dict[str, Any]], T] | None,
    ) -> T | None:
        """Parse a usage `document` for the detected protocol.

        `None` without a document, or on a CDM printer when `cdm_parser` is
        `None` (the CDM API has no counterpart).
        """
        if document is None:
            return None
        if not self._cdm:
            return parser(document)
        return cdm_parser(document) if cdm_parser is not None else None

    async def _safe[T](self, func: Callable[[], Awaitable[T]]) -> T | None:
        """Await `func`, turning any `HpPrinterError` into `None`."""
        try:
            return await func()
        except HpPrinterError:
            _LOGGER.debug("Optional endpoint unavailable for %s", func.__name__)
            return None

    async def _safe_request(self, endpoint: str) -> dict[str, Any] | None:
        """Fetch and parse `endpoint`, turning any `HpPrinterError` into `None`."""
        try:
            return await self._request(endpoint)
        except HpPrinterError:
            _LOGGER.debug("Optional endpoint unavailable: %s", endpoint)
            return None

    async def _request(self, endpoint: str) -> dict[str, Any]:
        """Fetch `endpoint` and parse it into a nested dict document."""
        url = self._base_url.with_path(endpoint)

        try:
            # Some printers ship self-signed certificates; redirect covered too.
            async with self._session.get(
                url, timeout=self._timeout, ssl=False
            ) as response:
                if response.status >= 400:  # noqa: PLR2004
                    message = f"{url} returned HTTP {response.status}"
                    raise HpPrinterHttpError(response.status, message)

                try:
                    content = await response.text()
                except UnicodeDecodeError as ex:
                    message = f"Could not decode response from {url}: {ex}"
                    raise HpPrinterParseError(message) from ex

                content_type = response.content_type
        except TimeoutError as ex:
            message = f"Timed out requesting {url}"
            raise HpPrinterTimeoutError(message) from ex
        except aiohttp.ClientSSLError as ex:
            message = f"TLS handshake with {url} failed: {ex}"
            raise HpPrinterSslError(message) from ex
        except aiohttp.ClientError as ex:
            message = f"Could not connect to {url}: {ex}"
            raise HpPrinterConnectionError(message) from ex

        if content_type in JSON_CONTENT_TYPES:
            return parse_json_document(content)

        return parse_document(content)
