# Copyright 2026 anchored-vwam-backtest contributors
"""Implementation of Bybit Demo Trading bot client."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from time import monotonic_ns, time as epoch_seconds
from typing import TYPE_CHECKING, Protocol, Self, cast, runtime_checkable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener

from poopec_2.validation import json_object, object_list, object_mapping, string

BYBIT_DEMO_URL = "https://api-demo.bybit.com"

if TYPE_CHECKING:
    from collections.abc import Mapping


def open_http(request: Request, *, timeout: float) -> object:
    """Open an exchange request only over HTTP or HTTPS.

    Returns:
        The transport response stream.

    Raises:
        ValueError: If the configured exchange URL uses a non-HTTP scheme.

    """
    if urlsplit(request.full_url).scheme not in {"http", "https"}:
        message = "Exchange requests require an HTTP or HTTPS URL"
        raise ValueError(message)
    return cast("object", build_opener().open(request, timeout=timeout))


@runtime_checkable
class ResponseStream(Protocol):
    """Readable context manager returned by the HTTP transport."""

    def read(self) -> bytes:
        """Read the response body."""
        ...

    def __enter__(self) -> Self:
        """Enter the response context."""
        ...

    def __exit__(self, *args: object) -> None:
        """Release the response context."""
        ...


def response_rows(value: object) -> list[dict[str, object]]:
    """Validate the object rows returned by a Bybit list endpoint.

    Returns:
        Rows with validated string keys.

    """
    return [object_mapping(row) for row in object_list(value)]


def _decode_response(handle: object) -> dict[str, object]:
    if not isinstance(handle, ResponseStream):
        message = "Expected a readable HTTP response"
        raise TypeError(message)
    with handle as response:
        return json_object(response.read().decode())


@dataclass(frozen=True, kw_only=True)
class PendingEntry:
    """Prices and quantity for one protected live entry."""

    side: str
    quantity: Decimal
    target: Decimal
    stop: Decimal
    link: str


class BybitLiveError(RuntimeError):
    """A credential-safe Bybit Demo Trading API error."""


class BybitTimestampError(BybitLiveError):
    """Bybit rejected the signed request timestamp."""


class OrderPermissionDenied(BybitLiveError):
    """Bybit explicitly refused to create the requested order."""


@dataclass
class BybitLiveClient:
    """Represent Bybit Demo Trading client."""

    api_key: str
    api_secret: str
    base_url: str = BYBIT_DEMO_URL
    timeout: float = 20.0
    recv_window: str = "5000"
    environment_name: str = "Bybit Demo Trading"
    user_agent: str = "poopec_2/1.0"

    _exchange_epoch_ms: int | None = field(default=None, init=False, repr=False)

    def _request(
        self, method: str, path: str, values: Mapping[str, object] | None = None
    ) -> dict[str, object]:
        # Only replay reads: a failed order response can still mean it executed.
        try:
            return self._request_once(method, path, values)
        except BybitTimestampError:
            if method != "GET":
                raise
            return self._request_once(method, path, values)

    def _request_once(
        self, method: str, path: str, values: Mapping[str, object] | None = None
    ) -> dict[str, object]:
        values = values or {}
        timestamp = str(
            int(epoch_seconds() * 1000) if self._exchange_epoch_ms is None
            else self._exchange_epoch_ms + monotonic_ns() // 1_000_000
        )
        query = urlencode(sorted(values.items())) if method == "GET" else ""
        body_text = "" if method == "GET" else json.dumps(values, separators=(",", ":"))
        signature = hmac.new(
            self.api_secret.encode(),
            f"{timestamp}{self.api_key}{self.recv_window}{query or body_text}".encode(),
            hashlib.sha256,
        ).hexdigest()
        url = f"{self.base_url.rstrip('/')}{path}" + (f"?{query}" if query else "")
        scheme = urlsplit(url).scheme
        if scheme not in {"http", "https"}:
            message = "Exchange requests require an HTTP or HTTPS URL"
            raise ValueError(message)
        headers = {
            "X-BAPI-API-KEY": self.api_key,
            "X-BAPI-TIMESTAMP": timestamp,
            "X-BAPI-RECV-WINDOW": self.recv_window,
            "X-BAPI-SIGN": signature,
            "Content-Type": "application/json",
            "User-Agent": self.user_agent,
        }
        data = body_text.encode() if body_text else None
        if scheme == "http":
            request = Request(
                f"http://{url.removeprefix('http://')}",
                data=data,
                method=method,
                headers=headers,
            )
        else:
            request = Request(
                f"https://{url.removeprefix('https://')}",
                data=data,
                method=method,
                headers=headers,
            )
        try:
            payload = _decode_response(open_http(request, timeout=self.timeout))
        except HTTPError as exc:
            with exc:
                detail = exc.read().decode(errors="replace")[:500]
            message = f"{self.environment_name} HTTP {exc.code}: {detail}"
            raise BybitLiveError(message) from None
        except (URLError, TimeoutError, TypeError, json.JSONDecodeError) as exc:
            message = f"{self.environment_name} request failed: {exc}"
            raise BybitLiveError(message) from None
        if payload.get("retCode") != 0:
            detail = payload.get("retMsg", "unexpected response")
            message = (
                f"{self.environment_name} {method} {path} API error"
                f" [{payload.get('retCode')}]: {detail}"
            )
            if payload.get("retCode") == 10002:
                # Use Bybit's clock at rejection, then advance it with elapsed time.
                server_ms = payload.get("time")
                if type(server_ms) is not int or server_ms <= 0:
                    match = re.search(r"server_timestamp\[(\d{1,16})\]", str(detail))
                    server_ms = int(match[1]) if match else None
                if isinstance(server_ms, int) and server_ms > 0:
                    self._exchange_epoch_ms = server_ms - monotonic_ns() // 1_000_000
                raise BybitTimestampError(message)
            if method == "POST" and path == "/v5/order/create" and payload.get("retCode") == 10005:
                raise OrderPermissionDenied(message)
            raise BybitLiveError(message)
        return object_mapping(payload.get("result", {}))

    def linear_perpetual(self, pair: str) -> dict[str, object]:
        """Resolve the active contract using Bybit Demo Trading instrument metadata."""
        base, quote = pair[:-4], pair[-4:]
        params = {"category": "linear", "baseCoin": base, "limit": "1000"}
        matches = []
        while True:
            page = self._request("GET", "/v5/market/instruments-info", params)
            for row in response_rows(page["list"]):
                if (
                    row.get("status") == "Trading"
                    and row.get("contractType") == "LinearPerpetual"
                    and row.get("baseCoin") == base
                    and row.get("quoteCoin") == row.get("settleCoin") == quote
                ):
                    matches.append(row)
            if not page.get("nextPageCursor"):
                break
            params["cursor"] = string(page["nextPageCursor"])
        if len(matches) != 1 or not string(matches[0]["symbol"]):
            raise BybitLiveError(f"Expected one active {pair} linear perpetual")
        return matches[0]

    def last_price(self, symbol: str) -> Decimal:
        """Read the latest traded price for a symbol.

        Returns:
            The exchange price as a decimal.

        Raises:
            BybitLiveError: If no ticker is returned.

        """
        rows = response_rows(
            self._request(
                "GET",
                "/v5/market/tickers",
                {"category": "linear", "symbol": symbol},
            )["list"]
        )
        if not rows:
            message = f"{self.environment_name} returned no ticker for {symbol}"
            raise BybitLiveError(message)
        return Decimal(str(rows[0]["lastPrice"]))

    def wallet_balance(self, currency: str) -> Decimal:
        """Read the settlement coin wallet balance from the unified account.

        Returns:
            The wallet balance, or zero when the coin is absent.

        """
        rows = response_rows(
            self._request(
                "GET",
                "/v5/account/wallet-balance",
                {"accountType": "UNIFIED", "coin": currency},
            )["list"]
        )
        coins = response_rows(rows[0].get("coin", [])) if rows else []
        coin = next((item for item in coins if item.get("coin") == currency), None)
        return Decimal(str((coin or {}).get("walletBalance", 0)))

    def position(self, symbol: str) -> Mapping[str, object] | None:
        """Read the first nonzero position for a symbol.

        Returns:
            An exchange position, or None when the account is flat.

        """
        rows = response_rows(
            self._request(
                "GET",
                "/v5/position/list",
                {"category": "linear", "symbol": symbol},
            )["list"]
        )
        return next((row for row in rows if Decimal(str(row["size"])) > 0), None)

    def tunnel_market_order(self, entry: PendingEntry, *, symbol: str) -> str:
        """Submit a one-way live entry with attached exchange SL/TP.

        Returns:
            The accepted exchange order identifier.

        Raises:
            BybitLiveError: If the acknowledgement lacks its order identity.

        """
        result = self._request(
            "POST",
            "/v5/order/create",
            {
                "category": "linear",
                "symbol": symbol,
                "side": entry.side,
                "orderType": "Market",
                "qty": format(entry.quantity, "f"),
                "positionIdx": 0,
                "orderLinkId": entry.link,
                "stopLoss": format(entry.stop, "f"),
                "takeProfit": format(entry.target, "f"),
                "tpslMode": "Full",
                "slOrderType": "Market",
                "tpOrderType": "Market",
            },
        )
        if not result.get("orderId"):
            msg = "Live entry acknowledgement has no order ID."
            raise BybitLiveError(msg)
        return string(result["orderId"])

    def set_protection(
        self,
        symbol: str,
        stop_loss: Decimal,
        take_profit: Decimal,
        *,
        trailing_distance: Decimal | None = None,
    ) -> None:
        """Set full-position stop loss and take profit.

        Raises:
            BybitLiveError: If the exchange rejects a protection update.

        """
        try:
            _ = self._request(
                "POST",
                "/v5/position/trading-stop",
                {
                    "category": "linear",
                    "symbol": symbol,
                    "positionIdx": 0,
                    "tpslMode": "Full",
                    "stopLoss": format(stop_loss, "f"),
                    "takeProfit": format(take_profit, "f"),
                    "slOrderType": "Market",
                    "tpOrderType": "Market",
                    **(
                        {"trailingStop": format(trailing_distance, "f")}
                        if trailing_distance is not None
                        else {}
                    ),
                },
            )
        except BybitLiveError as exc:
            # Bybit uses an error retCode for an idempotent protection update.
            # Existing exchange-side SL/TP is already the requested protection.
            if "not modified" not in str(exc).lower():
                raise

    def order_by_link(
        self, symbol: str, order_link_id: str
    ) -> Mapping[str, object] | None:
        """Find an order in active orders or execution history.

        Returns:
            The matching order, or None when neither endpoint finds it.

        """
        values = {
            "category": "linear",
            "symbol": symbol,
            "orderLinkId": order_link_id,
        }
        for endpoint in ("/v5/order/realtime", "/v5/order/history"):
            rows = response_rows(self._request("GET", endpoint, values)["list"])
            if rows:
                return rows[0]
        return None

    def open_order_symbols(self, settlement: str) -> set[str]:
        params = {"category": "linear", "settleCoin": settlement, "openOnly": 0, "limit": 50}
        symbols = set()
        while True:
            result = self._request("GET", "/v5/order/realtime", params)
            symbols.update(string(row["symbol"]) for row in response_rows(result["list"]))
            if not result.get("nextPageCursor"):
                return symbols
            params["cursor"] = string(result["nextPageCursor"])

    def has_open_orders(self, symbol: str) -> bool:
        """Check for active orders or additional result pages.

        Returns:
            Whether the exchange reports any open orders.

        """
        result = self._request(
            "GET",
            "/v5/order/realtime",
            {
                "category": "linear",
                "symbol": symbol,
                "openOnly": 0,
            },
        )
        return bool(response_rows(result["list"]) or result.get("nextPageCursor"))
