"""Tradier brokerage API providers."""
from __future__ import annotations

import logging
import os
from decimal import Decimal
from datetime import date, timedelta
from typing import Dict, List

import pandas as pd
import requests

from ..data_providers import MarketDataProvider

logger = logging.getLogger(__name__)

_BASE = "https://api.tradier.com"

# yfinance interval → Tradier timesales interval
_INTERVAL_MAP: Dict[str, str] = {
    "1m":   "1min",
    "5m":   "5min",
    "15m":  "15min",
    "1min": "1min",
    "5min": "5min",
    "15min":"15min",
}


class TradierMarketProvider(MarketDataProvider):
    """Real-time market data via Tradier brokerage API.

    Requires TRADIER_API_KEY environment variable (or pass api_key directly).
    Get your token at: web.tradier.com/user/api
    """

    def __init__(self, api_key: str | None = None) -> None:
        self._key = api_key or os.environ.get("TRADIER_API_KEY", "")
        if not self._key:
            raise ValueError("TRADIER_API_KEY is not set.")
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {self._key}",
            "Accept": "application/json",
        })

    # ── Internal HTTP helper ──────────────────────────────────────────────────

    def _get(self, path: str, params: Dict) -> Dict:
        url = f"{_BASE}/{path}"
        try:
            r = self._session.get(url, params=params, timeout=10)
            r.raise_for_status()
            return r.json()
        except Exception as exc:
            logger.warning("Tradier GET %s params=%s failed: %s", path, params, exc)
            return {}

    # ── MarketDataProvider interface ──────────────────────────────────────────

    def fetch_historical_ohlcv(self, ticker: str, days: int, interval: str) -> pd.DataFrame:
        """Daily OHLCV bars via /v1/markets/history."""
        end   = date.today()
        start = end - timedelta(days=days)

        data = self._get("v1/markets/history", {
            "symbol":   ticker,
            "interval": "daily",
            "start":    start.isoformat(),
            "end":      end.isoformat(),
        })

        raw = (data.get("history") or {}).get("day", [])
        if not raw:
            logger.debug("No historical data from Tradier for %s", ticker)
            return pd.DataFrame()

        if isinstance(raw, dict):   # single-row edge case
            raw = [raw]

        df = pd.DataFrame(raw)
        df.index = pd.to_datetime(df["date"])
        df.index.name = None
        return df.rename(columns={
            "open": "Open", "high": "High",
            "low":  "Low",  "close": "Close", "volume": "Volume",
        })[["Open", "High", "Low", "Close", "Volume"]]

    def fetch_intraday_ohlcv(self, ticker: str, interval: str) -> pd.DataFrame:
        """Intraday OHLCV bars via /v1/markets/timesales (today only)."""
        tradier_interval = _INTERVAL_MAP.get(interval, "5min")
        today = date.today().isoformat()

        data = self._get("v1/markets/timesales", {
            "symbol":         ticker,
            "interval":       tradier_interval,
            "start":          f"{today} 09:30",
            "end":            f"{today} 16:00",
            "session_filter": "open",
        })

        raw = (data.get("series") or {}).get("data", [])
        if not raw:
            logger.debug("No intraday data from Tradier for %s (market may be closed)", ticker)
            return pd.DataFrame()

        if isinstance(raw, dict):   # single-bar edge case
            raw = [raw]

        df = pd.DataFrame(raw)
        df.index = pd.to_datetime(df["time"])
        df.index.name = None
        return df.rename(columns={
            "open": "Open", "high": "High",
            "low":  "Low",  "close": "Close", "volume": "Volume",
        })[["Open", "High", "Low", "Close", "Volume"]]

    def fetch_batch_quotes(self, tickers: List[str]) -> Dict[str, Dict]:
        """Single API call returning live quotes for all tickers."""
        if not tickers:
            return {}
        data = self._get("v1/markets/quotes", {"symbols": ",".join(tickers), "greeks": "false"})
        raw = (data.get("quotes") or {}).get("quote", [])
        if isinstance(raw, dict):  # single-ticker edge case
            raw = [raw]
        return {q["symbol"]: q for q in raw if isinstance(q, dict)}

    def fetch_premarket_snapshot(self, ticker: str) -> Dict:
        """Real-time quote via /v1/markets/quotes."""
        data = self._get("v1/markets/quotes", {"symbols": ticker})

        quote = (data.get("quotes") or {}).get("quote", {})
        if isinstance(quote, list):     # batch response edge case
            quote = quote[0] if quote else {}

        return {
            "last_price":        quote.get("last"),
            "pre_market_price":  quote.get("last"),   # Tradier exposes latest trade as 'last'
            "pre_market_volume": quote.get("volume"),
            "prevclose":         quote.get("prevclose"),
            "bid":               quote.get("bid"),
            "ask":               quote.get("ask"),
        }


class TradierTradingProvider:
    """Small Tradier trading client for equity limit orders.

    Defaults to Tradier's sandbox host for order placement. Set
    TRADIER_TRADING_BASE_URL=https://api.tradier.com to send live orders.
    """

    def __init__(
        self,
        api_key: str | None = None,
        account_id: str | None = None,
        base_url: str | None = None,
    ) -> None:
        self._key = api_key or os.environ.get("TRADIER_TRADING_API_KEY") or os.environ.get("TRADIER_API_KEY", "")
        self._account_id = account_id or os.environ.get("TRADIER_ACCOUNT_ID", "")
        self._base_url = (base_url or os.environ.get("TRADIER_TRADING_BASE_URL") or "https://sandbox.tradier.com").rstrip("/")

        if not self._key:
            raise ValueError("TRADIER_TRADING_API_KEY or TRADIER_API_KEY is not set.")
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {self._key}",
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        })

    def _raise_for_error(self, body: Dict, response: requests.Response) -> None:
        if response.status_code < 400:
            return

        message = body.get("error") or body.get("errors") or body
        fault = body.get("fault") if isinstance(body, dict) else None
        fault_string = fault.get("faultstring", "") if isinstance(fault, dict) else ""
        if "Invalid API call as no apiproduct match found" in fault_string:
            message = (
                "Tradier token/base URL mismatch. The trading client is using "
                f"{self._base_url}. If this is a live Tradier token, set "
                "TRADIER_TRADING_BASE_URL=https://api.tradier.com. If you want paper "
                "trading, use a sandbox token with https://sandbox.tradier.com."
            )

        raise requests.HTTPError(str(message), response=response)

    def _account_id_or_discover(self) -> str:
        if self._account_id:
            return self._account_id

        url = f"{self._base_url}/v1/user/profile"
        response = self._session.get(url, timeout=10)
        try:
            body = response.json()
        except ValueError:
            body = {"error": response.text}

        self._raise_for_error(body, response)

        accounts = (body.get("profile") or {}).get("account", [])
        if isinstance(accounts, dict):
            accounts = [accounts]

        active_accounts = [
            account
            for account in accounts
            if isinstance(account, dict) and account.get("status") != "closed"
        ]
        account = active_accounts[0] if active_accounts else (accounts[0] if accounts else {})
        self._account_id = account.get("account_number", "")
        if not self._account_id:
            raise ValueError("TRADIER_ACCOUNT_ID is not set and no account number was returned by Tradier.")

        return self._account_id

    def place_equity_limit_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: int,
        price: Decimal,
        duration: str = "day",
        preview: bool = True,
        tag: str | None = None,
    ) -> Dict:
        """Place or preview an equity limit order through Tradier."""
        payload = {
            "class": "equity",
            "symbol": symbol,
            "side": side,
            "quantity": quantity,
            "type": "limit",
            "duration": duration,
            "price": str(price),
            "preview": str(preview).lower(),
        }
        if tag:
            payload["tag"] = tag

        url = f"{self._base_url}/v1/accounts/{self._account_id_or_discover()}/orders"
        response = self._session.post(url, data=payload, timeout=10)
        try:
            body = response.json()
        except ValueError:
            body = {"error": response.text}

        self._raise_for_error(body, response)

        return body

    def fetch_orders(self) -> Dict:
        """Fetch today's orders for the configured Tradier account."""
        url = f"{self._base_url}/v1/accounts/{self._account_id_or_discover()}/orders"
        response = self._session.get(url, timeout=10)
        try:
            body = response.json()
        except ValueError:
            body = {"error": response.text}

        self._raise_for_error(body, response)

        return body

    def fetch_balances(self) -> Dict:
        """Fetch account balances."""
        url = f"{self._base_url}/v1/accounts/{self._account_id_or_discover()}/balances"
        response = self._session.get(url, timeout=10)
        try:
            body = response.json()
        except ValueError:
            body = {"error": response.text}

        self._raise_for_error(body, response)

        return body

    def fetch_positions(self) -> Dict:
        """Fetch account positions."""
        url = f"{self._base_url}/v1/accounts/{self._account_id_or_discover()}/positions"
        response = self._session.get(url, timeout=10)
        try:
            body = response.json()
        except ValueError:
            body = {"error": response.text}

        self._raise_for_error(body, response)

        return body

    def fetch_order(self, order_id: int | str) -> Dict:
        """Fetch a single order by ID."""
        url = f"{self._base_url}/v1/accounts/{self._account_id_or_discover()}/orders/{order_id}"
        response = self._session.get(url, timeout=10)
        try:
            body = response.json()
        except ValueError:
            body = {"error": response.text}

        self._raise_for_error(body, response)

        return body

    def cancel_order(self, order_id: int | str) -> Dict:
        """Cancel an open or pending order."""
        url = f"{self._base_url}/v1/accounts/{self._account_id_or_discover()}/orders/{order_id}"
        response = self._session.delete(url, timeout=10)
        try:
            body = response.json()
        except ValueError:
            body = {"ok": response.ok, "status_code": response.status_code}

        self._raise_for_error(body, response)

        return body

    def change_order(
        self,
        order_id: int | str,
        *,
        order_type: str,
        duration: str,
        price: Decimal,
        tag: str | None = None,
    ) -> Dict:
        """Change a working limit order's price/duration."""
        payload = {
            "type": order_type,
            "duration": duration,
            "price": str(price),
        }
        if tag:
            payload["tag"] = tag

        url = f"{self._base_url}/v1/accounts/{self._account_id_or_discover()}/orders/{order_id}"
        response = self._session.put(url, data=payload, timeout=10)
        try:
            body = response.json()
        except ValueError:
            body = {"error": response.text}

        self._raise_for_error(body, response)

        return body

    def place_bracket_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: int,
        entry_price: Decimal,
        profit_price: Decimal,
        stop_price: Decimal,
        duration: str = "day",
        preview: bool = True,
        tag: str | None = None,
    ) -> Dict:
        """OTOCO bracket: entry limit triggers OCO(profit limit + stop loss).

        Places all three legs atomically — if entry fills the broker automatically
        manages the OCO exit pair without requiring a server-side monitor.
        """
        exit_side = "sell" if side == "buy" else "buy_to_cover"
        payload: Dict[str, str] = {
            "class": "otoco",
            "duration": duration,
            "preview": str(preview).lower(),
            "symbol[0]": symbol,
            "side[0]": side,
            "quantity[0]": str(quantity),
            "type[0]": "limit",
            "price[0]": str(entry_price),
            "symbol[1]": symbol,
            "side[1]": exit_side,
            "quantity[1]": str(quantity),
            "type[1]": "limit",
            "price[1]": str(profit_price),
            "symbol[2]": symbol,
            "side[2]": exit_side,
            "quantity[2]": str(quantity),
            "type[2]": "stop",
            "stop[2]": str(stop_price),
        }
        if tag:
            payload["tag"] = tag

        url = f"{self._base_url}/v1/accounts/{self._account_id_or_discover()}/orders"
        response = self._session.post(url, data=payload, timeout=10)
        try:
            body = response.json()
        except ValueError:
            body = {"error": response.text}

        self._raise_for_error(body, response)
        return body

    def place_oco_exit(
        self,
        *,
        symbol: str,
        side: str,
        quantity: int,
        profit_price: Decimal,
        stop_price: Decimal,
        duration: str = "day",
        tag: str | None = None,
    ) -> Dict:
        """OCO exit pair: profit limit + stop loss (placed after entry fills).

        One-Cancels-Other: whichever leg fills first cancels the other,
        ensuring the position is closed exactly once.
        """
        payload: Dict[str, str] = {
            "class": "oco",
            "duration": duration,
            "symbol[0]": symbol,
            "side[0]": side,
            "quantity[0]": str(quantity),
            "type[0]": "limit",
            "price[0]": str(profit_price),
            "symbol[1]": symbol,
            "side[1]": side,
            "quantity[1]": str(quantity),
            "type[1]": "stop",
            "stop[1]": str(stop_price),
        }
        if tag:
            payload["tag"] = tag

        url = f"{self._base_url}/v1/accounts/{self._account_id_or_discover()}/orders"
        response = self._session.post(url, data=payload, timeout=10)
        try:
            body = response.json()
        except ValueError:
            body = {"error": response.text}

        self._raise_for_error(body, response)
        return body

    def place_market_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: int,
        duration: str = "day",
        tag: str | None = None,
    ) -> Dict:
        """Market order — used for EOD flat and emergency position exits."""
        payload: Dict[str, str] = {
            "class": "equity",
            "symbol": symbol,
            "side": side,
            "quantity": str(quantity),
            "type": "market",
            "duration": duration,
        }
        if tag:
            payload["tag"] = tag

        url = f"{self._base_url}/v1/accounts/{self._account_id_or_discover()}/orders"
        response = self._session.post(url, data=payload, timeout=10)
        try:
            body = response.json()
        except ValueError:
            body = {"error": response.text}

        self._raise_for_error(body, response)
        return body
