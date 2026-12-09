# Copyright 2026 Simone Chemelli and contributors
# SPDX-License-Identifier: Apache-2.0

"""Async client for an HP printer's embedded web server (EWS)."""

from __future__ import annotations

import asyncio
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
    family) dropped the `/DevMgmt/*.xml` pages for a JSON "CDM" API. Every
    method requests its own endpoint of the protocol known so far (XML while
    unknown), so an XML printer costs no extra request. Only when an XML
    endpoint answers HTTP 404 before the protocol is known is the status
    endpoint checked, and only `status()` ever switches the protocol: on a
    404 from the current status endpoint it tries the other one and keeps
    whichever answers, so a firmware change is picked up without a reload.
    `device()`, `status()`, `consumables()` and the usage accessors work
    with both protocols. On a CDM printer, `scan_usage()` (CDM has no scan
    application counters) and `adapters()`, `eprint()`, `wifi()`,
    `io_config()` and `logs()` (no unauthenticated CDM counterpart) raise
    `HpPrinterUnsupportedError` without making a CDM request.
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
        # Lets calls started together on a fresh client share one detection.
        self._detection_lock = asyncio.Lock()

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
        document, is_cdm = await self._fetch(
            ENDPOINT_PRODUCT_CONFIG, ENDPOINT_CDM_IDENTITY
        )

        return parse_cdm_device(document) if is_cdm else parse_device(document)

    async def status(self) -> HpPrinterStatus:
        """Fetch the printer's current operational status.

        This is the one call that decides the protocol. It asks the status
        endpoint of the protocol known so far (XML while unknown); only if
        that answers HTTP 404 is the other protocol's status endpoint tried,
        and whichever answers is kept for every later call. Any other error
        (another HTTP status, a timeout, a connection or TLS failure) is
        raised without switching. If both status endpoints fail, the second
        error is raised from the first.
        """
        is_cdm = self._speaks_cdm()

        try:
            status = await self._status(cdm=is_cdm)
        except HpPrinterHttpError as ex:
            if ex.status != HTTPStatus.NOT_FOUND:
                raise
            try:
                status = await self._status(cdm=not is_cdm)
            except HpPrinterError as other_ex:
                raise other_ex from ex
            is_cdm = not is_cdm
            _LOGGER.debug(
                "%s speaks the %s API", self._base_url, "CDM" if is_cdm else "XML"
            )

        self._cdm = is_cdm
        return status

    async def consumables(self) -> dict[str, HpConsumable]:
        """Fetch the merged ink/toner consumables, keyed by `consumable_id`."""
        config_document, is_cdm = await self._fetch(
            ENDPOINT_CONSUMABLE_CONFIG, ENDPOINT_CDM_SUPPLIES
        )
        if is_cdm:
            return parse_cdm_consumables(config_document)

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
        known so far (XML until a CDM printer was detected), and no request
        is made for it.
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
        document, _ = await self._fetch(ENDPOINT_ADAPTERS, None)

        return parse_adapters(document)

    async def eprint(self) -> HpEPrint:
        """Fetch HP ePrint cloud printing configuration."""
        document, _ = await self._fetch(ENDPOINT_EPRINT_CONFIG, None)

        return parse_eprint(document)

    async def wifi(self) -> HpWifi:
        """Fetch Wireless Direct configuration."""
        document, _ = await self._fetch(ENDPOINT_NET_APPS_SECURE, None)

        return parse_wifi(document)

    async def io_config(self) -> HpIOConfig:
        """Fetch the network adaptor configuration and statistics."""
        document, _ = await self._fetch(ENDPOINT_IO_CONFIG, None)

        return parse_io_config(document)

    async def logs(self) -> HpProductLogs:
        """Fetch the printer's event, error and job logs."""
        document, _ = await self._fetch(ENDPOINT_PRODUCT_LOGS, None)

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

    async def _status(self, *, cdm: bool) -> HpPrinterStatus:
        """Request and parse the XML or the CDM status endpoint."""
        if cdm:
            return parse_cdm_status(await self._request(ENDPOINT_CDM_STATUS))

        return parse_status(await self._request(ENDPOINT_PRODUCT_STATUS))

    async def _fetch(
        self, endpoint: str, cdm_endpoint: str | None
    ) -> tuple[dict[str, Any], bool]:
        """Request `endpoint`, or `cdm_endpoint` on a CDM printer.

        Returns the document and whether it came from the CDM API. While
        the protocol is unknown, the XML `endpoint` is requested first; only
        if it answers HTTP 404 is the protocol checked, once, through
        :meth:`status` (calls started together wait for that one check):

        - it finds CDM: `cdm_endpoint` is requested instead;
        - it finds XML: the 404 is raised;
        - it fails with an HTTP error: the 404 is raised with that error
          attached as context, and the client stays on XML until
          :meth:`status` finds another protocol, so the check is not
          repeated after every 404;
        - it fails otherwise (timeout, connection, TLS, parse error): that
          error is raised and the protocol stays unknown.

        `cdm_endpoint` is `None` for data the CDM API does not have: on a
        CDM printer that raises `HpPrinterUnsupportedError` without a
        request.
        """
        if self._cdm:
            return await self._request_cdm(endpoint, cdm_endpoint), True

        try:
            return await self._request(endpoint), False
        except HpPrinterHttpError as ex:
            if self._cdm is not None or ex.status != HTTPStatus.NOT_FOUND:
                raise
            async with self._detection_lock:
                # A call that waited here reuses the detection that ran first.
                if self._cdm is None:
                    try:
                        await self.status()
                    except HpPrinterHttpError:
                        # Keep XML until `status()` itself finds another
                        # protocol, so a failing status endpoint is not checked
                        # again after every 404; `status()` still tries both.
                        self._cdm = False
                        raise ex  # noqa: B904 - status error kept as context
            # `status()` just stored the protocol; read it anew, not narrowed.
            if not self._speaks_cdm():
                raise
            return await self._request_cdm(endpoint, cdm_endpoint), True

    def _speaks_cdm(self) -> bool:
        """Return whether the printer is known to speak the CDM API."""
        return self._cdm is True

    async def _request_cdm(
        self, endpoint: str, cdm_endpoint: str | None
    ) -> dict[str, Any]:
        """Request the CDM counterpart of `endpoint`, if the CDM API has one."""
        if cdm_endpoint is None:
            message = f"{self._base_url} speaks CDM, which has no {endpoint}"
            raise HpPrinterUnsupportedError(message)

        return await self._request(cdm_endpoint)

    async def _usage_document(self) -> dict[str, Any]:
        """Fetch the usage counters document of the printer's protocol."""
        document, _ = await self._fetch(
            ENDPOINT_PRODUCT_USAGE, ENDPOINT_CDM_LIFETIME_COUNTERS
        )
        return document

    async def _usage[T](
        self,
        document: dict[str, Any] | None,
        parser: Callable[[dict[str, Any]], T],
        cdm_parser: Callable[[dict[str, Any]], T] | None,
    ) -> T:
        """Parse `document` (fetched if `None`) for one usage accessor.

        A supplied `document` is parsed for the protocol known so far,
        without a request.
        """
        if document is None:
            cdm_endpoint = ENDPOINT_CDM_LIFETIME_COUNTERS if cdm_parser else None
            document, is_cdm = await self._fetch(ENDPOINT_PRODUCT_USAGE, cdm_endpoint)
        else:
            is_cdm = self._speaks_cdm()

        if not is_cdm:
            return parser(document)
        if cdm_parser is None:
            raise self._unsupported_usage_error()
        return cdm_parser(document)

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
