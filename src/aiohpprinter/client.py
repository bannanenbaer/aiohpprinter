# Copyright 2026 Simone Chemelli and contributors
# SPDX-License-Identifier: Apache-2.0

"""Async client for an HP printer's embedded web server (EWS)."""

from __future__ import annotations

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
)
from .models import HpPrinterData
from .parsers import (
    parse_adapters,
    parse_cdm_consumables,
    parse_cdm_copy_usage,
    parse_cdm_device,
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

    @property
    def uses_cdm(self) -> bool | None:
        """Return whether the printer is served through the JSON CDM API.

        `None` until the first successful :meth:`status` call detected it.
        """
        return self._cdm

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
        if self._cdm:
            return parse_cdm_device(await self._request(ENDPOINT_CDM_IDENTITY))

        try:
            document = await self._request(ENDPOINT_PRODUCT_CONFIG)
        except HpPrinterHttpError as ex:
            if self._cdm is False or ex.status != 404:  # noqa: PLR2004
                raise
            device = parse_cdm_device(await self._request(ENDPOINT_CDM_IDENTITY))
            self._cdm = True
            return device

        return parse_device(document)

    async def status(self) -> HpPrinterStatus:
        """Fetch the printer's current operational status.

        Printers whose firmware dropped ``/DevMgmt/ProductStatusDyn.xml``
        (HTTP 404) are retried on the JSON CDM status endpoint; the protocol
        that answered is remembered for every later request.
        """
        if self._cdm:
            return parse_cdm_status(await self._request(ENDPOINT_CDM_STATUS))

        try:
            document = await self._request(ENDPOINT_PRODUCT_STATUS)
        except HpPrinterHttpError as ex:
            if self._cdm is False or ex.status != 404:  # noqa: PLR2004
                raise
            status = parse_cdm_status(await self._request(ENDPOINT_CDM_STATUS))
            self._cdm = True
            _LOGGER.debug("%s speaks the CDM API", self._base_url)
            return status

        self._cdm = False
        return parse_status(document)

    async def consumables(self) -> dict[str, HpConsumable]:
        """Fetch the merged ink/toner consumables, keyed by `consumable_id`."""
        if self._cdm:
            return parse_cdm_consumables(await self._request(ENDPOINT_CDM_SUPPLIES))

        config_document = await self._request(ENDPOINT_CONSUMABLE_CONFIG)
        usage_document = await self._request(ENDPOINT_PRODUCT_USAGE)

        return parse_consumables(config_document, usage_document)

    async def printer_usage(
        self,
        document: dict[str, Any] | None = None,
    ) -> HpPrinterUsage:
        """Fetch cumulative printer engine page counters.

        `document` lets callers that already fetched `ProductUsageDyn` (for
        example :meth:`update`) reuse it instead of requesting it again.
        """
        if document is None:
            document = await self._request(ENDPOINT_PRODUCT_USAGE)

        return parse_printer_usage(document)

    async def scanner_usage(
        self,
        document: dict[str, Any] | None = None,
    ) -> HpScannerUsage:
        """Fetch cumulative scanner engine page counters.

        See :meth:`printer_usage` for the meaning of `document`.
        """
        if document is None:
            document = await self._request(ENDPOINT_PRODUCT_USAGE)

        return parse_scanner_usage(document)

    async def scan_usage(
        self,
        document: dict[str, Any] | None = None,
    ) -> HpScanUsage:
        """Fetch cumulative scan application page counters.

        See :meth:`printer_usage` for the meaning of `document`.
        """
        if document is None:
            document = await self._request(ENDPOINT_PRODUCT_USAGE)

        return parse_scan_usage(document)

    async def copy_usage(
        self,
        document: dict[str, Any] | None = None,
    ) -> HpCopyUsage:
        """Fetch cumulative copy application page counters.

        See :meth:`printer_usage` for the meaning of `document`.
        """
        if document is None:
            document = await self._request(ENDPOINT_PRODUCT_USAGE)

        return parse_copy_usage(document)

    async def fax_usage(
        self,
        document: dict[str, Any] | None = None,
    ) -> HpFaxUsage:
        """Fetch cumulative fax application page counters.

        See :meth:`printer_usage` for the meaning of `document`.
        """
        if document is None:
            document = await self._request(ENDPOINT_PRODUCT_USAGE)

        return parse_fax_usage(document)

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

        if self._cdm:
            return await self._update_cdm(status)

        usage_document = await self._safe_request(ENDPOINT_PRODUCT_USAGE)
        config_document = await self._safe_request(ENDPOINT_CONSUMABLE_CONFIG)

        return HpPrinterData(
            online=True,
            device=await self._safe(self.device),
            status=status,
            consumables=parse_consumables(config_document, usage_document),
            genuine_supplies_only=(
                parse_genuine_supplies_only(config_document)
                if config_document is not None
                else None
            ),
            printer_usage=(
                parse_printer_usage(usage_document)
                if usage_document is not None
                else None
            ),
            scanner_usage=(
                parse_scanner_usage(usage_document)
                if usage_document is not None
                else None
            ),
            scan_usage=(
                parse_scan_usage(usage_document) if usage_document is not None else None
            ),
            copy_usage=(
                parse_copy_usage(usage_document) if usage_document is not None else None
            ),
            fax_usage=(
                parse_fax_usage(usage_document) if usage_document is not None else None
            ),
            adapters=await self._safe(self.adapters) or [],
            eprint=await self._safe(self.eprint),
            wifi=await self._safe(self.wifi),
            io_config=await self._safe(self.io_config),
            logs=await self._safe(self.logs),
        )

    async def _update_cdm(self, status: HpPrinterStatus) -> HpPrinterData:
        """Collect everything a CDM-only printer answers without authentication."""
        supplies = await self._safe_request(ENDPOINT_CDM_SUPPLIES)
        counters = await self._safe_request(ENDPOINT_CDM_LIFETIME_COUNTERS)

        return HpPrinterData(
            online=True,
            device=await self._safe(self.device),
            status=status,
            consumables=parse_cdm_consumables(supplies) if supplies else {},
            printer_usage=parse_cdm_printer_usage(counters) if counters else None,
            scanner_usage=parse_cdm_scanner_usage(counters) if counters else None,
            copy_usage=parse_cdm_copy_usage(counters) if counters else None,
        )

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
