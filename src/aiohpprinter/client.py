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
    family) dropped the `/DevMgmt/*.xml` pages for a JSON "CDM" API. The
    first XML endpoint answering HTTP 404 is retried on its CDM
    counterpart, and the protocol that answered is used from then on.
    `device()`, `status()`, `consumables()` and the usage accessors work
    with both; the CDM API has no scan application counters (`scan_usage()`
    raises `HpPrinterUnsupportedError`), and `adapters()`, `eprint()`,
    `wifi()`, `io_config()` and `logs()` have no unauthenticated CDM
    counterpart, so they keep requesting their XML endpoint.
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
        document = await self._fetch(ENDPOINT_PRODUCT_CONFIG, ENDPOINT_CDM_IDENTITY)

        return parse_cdm_device(document) if self._cdm else parse_device(document)

    async def status(self) -> HpPrinterStatus:
        """Fetch the printer's current operational status."""
        document = await self._fetch(ENDPOINT_PRODUCT_STATUS, ENDPOINT_CDM_STATUS)

        return parse_cdm_status(document) if self._cdm else parse_status(document)

    async def consumables(self) -> dict[str, HpConsumable]:
        """Fetch the merged ink/toner consumables, keyed by `consumable_id`."""
        document = await self._fetch(ENDPOINT_CONSUMABLE_CONFIG, ENDPOINT_CDM_SUPPLIES)

        if self._cdm:
            return parse_cdm_consumables(document)

        usage_document = await self._request(ENDPOINT_PRODUCT_USAGE)

        return parse_consumables(document, usage_document)

    async def printer_usage(
        self,
        document: dict[str, Any] | None = None,
    ) -> HpPrinterUsage:
        """Fetch cumulative printer engine page counters.

        `document` lets callers that already fetched the usage document
        (`ProductUsageDyn`, or `lifetimeCounters` on a CDM printer) reuse it
        instead of requesting it again; it is parsed for the protocol the
        client detected.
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
        document = await self._request(ENDPOINT_ADAPTERS)

        return parse_adapters(document)

    async def eprint(self) -> HpEPrint:
        """Fetch HP ePrint cloud printing configuration."""
        document = await self._request(ENDPOINT_EPRINT_CONFIG)

        return parse_eprint(document)

    async def wifi(self) -> HpWifi:
        """Fetch Wireless Direct configuration."""
        document = await self._request(ENDPOINT_NET_APPS_SECURE)

        return parse_wifi(document)

    async def io_config(self) -> HpIOConfig:
        """Fetch the network adaptor configuration and statistics."""
        document = await self._request(ENDPOINT_IO_CONFIG)

        return parse_io_config(document)

    async def logs(self) -> HpProductLogs:
        """Fetch the printer's event, error and job logs."""
        document = await self._request(ENDPOINT_PRODUCT_LOGS)

        return parse_logs(document)

    async def update(self) -> HpPrinterData:
        """Fetch everything the printer currently supports.

        Only the status endpoint is treated as required: if the printer
        does not answer it, `update` returns immediately with
        `online=False` and every other field left at its default. Every
        other endpoint is optional - a missing or failing one leaves its
        field `None` (or an empty list) without aborting the rest of the
        update, since printer models differ in which features they expose.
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

    async def _fetch(self, endpoint: str, cdm_endpoint: str) -> dict[str, Any]:
        """Fetch `endpoint`, or `cdm_endpoint` on a printer that only speaks CDM.

        Firmware that dropped the `/DevMgmt/*.xml` pages answers them with
        HTTP 404. Until the protocol is known, such a 404 is retried on the
        CDM counterpart; whichever answers is remembered in `self._cdm` for
        every later request, and tells the caller which parser to use. If
        the CDM endpoint fails too, the original XML error is raised.
        """
        if self._cdm:
            return await self._request(cdm_endpoint)

        try:
            document = await self._request(endpoint)
        except HpPrinterHttpError as ex:
            if self._cdm is False or ex.status != HTTPStatus.NOT_FOUND:
                raise
            try:
                document = await self._request(cdm_endpoint)
            except HpPrinterError as cdm_ex:
                raise ex from cdm_ex
            _LOGGER.debug("%s speaks the CDM API", self._base_url)
            self._cdm = True
            return document

        self._cdm = False
        return document

    async def _usage_document(self) -> dict[str, Any]:
        """Fetch the usage counters document of whichever protocol answers."""
        return await self._fetch(ENDPOINT_PRODUCT_USAGE, ENDPOINT_CDM_LIFETIME_COUNTERS)

    async def _usage[T](
        self,
        document: dict[str, Any] | None,
        parser: Callable[[dict[str, Any]], T],
        cdm_parser: Callable[[dict[str, Any]], T] | None,
    ) -> T:
        """Parse `document` (fetched if `None`) for one usage accessor."""
        if document is None:
            document = await self._usage_document()

        result = self._parse_usage(document, parser, cdm_parser)
        if result is None:
            message = f"{self._base_url} has no such usage counters in the CDM API"
            raise HpPrinterUnsupportedError(message)

        return result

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
