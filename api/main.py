from __future__ import annotations

import dataclasses
import asyncio
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import asynccontextmanager
from datetime import datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Literal

import pandas as pd
import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from api.auth import AUTH_USERNAME, create_token, decode_token, verify_password

from api.autotrader import AutoTrader
from api.paper_broker import PaperBroker
from api.database import (
    init_db,
    watchlist_list, watchlist_add, watchlist_remove, watchlist_clear,
    screener_list, screener_add, screener_remove, screener_clear, screener_reorder,
    journal_add, journal_recent, risk_control_set,
    auto_position_list,
    paper_session_list, paper_session_trades,
)
from api.risk import active_orders, load_risk_config, risk_status, validate_order, load_trade_targets

from stock_finder import Scanner, ScanConfig, ScanMode
from stock_finder.utils import normalize_ticker
from stock_finder.config import GateConfig, WeightConfig
from stock_finder.providers import (
    TradierMarketProvider,
    TradierTradingProvider,
    YFinanceMarketProvider,
    YFinanceNewsProvider,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

# Global AutoTrader singleton — created and started via POST /auto/session/start
_autotrader: AutoTrader | None = None

# Auto-select market data provider
_tradier_key = os.environ.get("TRADIER_API_KEY")
if _tradier_key:
    logger.info("Using TradierMarketProvider (real-time data)")
else:
    logger.info("Using YFinanceMarketProvider (no TRADIER_API_KEY set)")

def _market_provider():
    if _tradier_key:
        return TradierMarketProvider(api_key=_tradier_key)
    return YFinanceMarketProvider()

# Try to import AgentScanner — only available when anthropic package is installed
_agent_available = False
try:
    from stock_finder.agent import AgentScanner
    if os.environ.get("ANTHROPIC_API_KEY"):
        _agent_available = True
        logger.info("AgentScanner ready (Claude Haiku)")
    else:
        logger.info("ANTHROPIC_API_KEY not set — agent mode disabled")
except ImportError:
    logger.info("anthropic package not installed — agent mode disabled")

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield

app = FastAPI(title="Stock Finder API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["*"],
)

# ── Auth routes skipped by middleware ─────────────────────────────────────────
_PUBLIC_PATHS = {"/health", "/auth/login", "/auth/logout", "/auth/me"}

@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    if os.environ.get("PYTEST_CURRENT_TEST") and os.environ.get("APP_ENV", "").lower() not in {"prod", "production"}:
        return await call_next(request)
    if request.url.path in _PUBLIC_PATHS:
        return await call_next(request)
    token = request.cookies.get("session_token")
    if not token or not decode_token(token):
        return JSONResponse(status_code=401, content={"detail": "Not authenticated"})
    return await call_next(request)


# ── Auth endpoints ─────────────────────────────────────────────────────────────
class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/auth/login")
async def auth_login(body: LoginRequest, response: Response):
    if body.username != AUTH_USERNAME or not verify_password(body.password):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = create_token(body.username)
    secure_cookie = os.environ.get("AUTH_COOKIE_SECURE", "").lower() in {"1", "true", "yes"} or (
        os.environ.get("APP_ENV", "").lower() in {"prod", "production"}
    )
    response.set_cookie(
        key="session_token",
        value=token,
        httponly=True,
        secure=secure_cookie,
        samesite="strict",
        max_age=86400,
    )
    return {"status": "ok", "username": body.username}


@app.post("/auth/logout")
async def auth_logout(response: Response):
    response.delete_cookie("session_token")
    return {"status": "ok"}


@app.get("/auth/me")
async def auth_me(request: Request):
    token = request.cookies.get("session_token")
    user = decode_token(token) if token else None
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return {"username": user}


class GateRequest(BaseModel):
    min_rvol: float = 1.5
    min_atr: float = 0.50
    min_volume: int = 2_000_000
    min_price: float = 10.00


class WeightRequest(BaseModel):
    volume: float = 0.35
    technical: float = 0.45
    catalyst: float = 0.20


class ScanRequest(BaseModel):
    tickers: list[str] = Field(min_length=1)
    mode: str = "pre_market"
    max_top_picks: int = 3
    output_limit: int = 10
    include_news: bool = True
    agent: bool = False
    gates: GateRequest = Field(default_factory=GateRequest)
    weights: WeightRequest = Field(default_factory=WeightRequest)


class EquityLimitOrderRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=12)
    side: Literal["buy", "sell", "sell_short", "buy_to_cover"] = "buy"
    quantity: int = Field(ge=1, le=10)
    price: Decimal = Field(gt=Decimal("0"), le=Decimal("50.00"))
    duration: Literal["day", "gtc", "pre", "post"] = "day"
    preview: bool = True
    tag: str | None = Field(default=None, max_length=64)


class EquityOrderChangeRequest(BaseModel):
    type: Literal["limit"] = "limit"
    duration: Literal["day", "gtc", "pre", "post"] = "day"
    price: Decimal = Field(gt=Decimal("0"), le=Decimal("50.00"))
    tag: str | None = Field(default=None, max_length=64)


class KillSwitchRequest(BaseModel):
    enabled: bool
    reason: str = ""
    cancel_open_orders: bool = False


def _serialize(result) -> dict:
    raw = dataclasses.asdict(result)
    return json.loads(
        json.dumps(raw, default=lambda o: o.value if hasattr(o, "value") else str(o))
    )


def _build_config(request: ScanRequest) -> ScanConfig:
    return ScanConfig(
        basket=request.tickers,
        mode=ScanMode(request.mode),
        max_top_picks=request.max_top_picks,
        output_limit=request.output_limit,
        include_news=request.include_news,
        include_filings=request.include_news,
        include_analyst_actions=request.include_news,
        gates=GateConfig(
            min_rvol=request.gates.min_rvol,
            min_atr=request.gates.min_atr,
            min_volume=request.gates.min_volume,
            min_price=request.gates.min_price,
        ),
        weights=WeightConfig(
            volume=request.weights.volume,
            technical=request.weights.technical,
            catalyst=request.weights.catalyst,
        ),
    )


def _run_scan_payload(request: ScanRequest) -> dict:
    config = _build_config(request)
    scanner = Scanner(
        market_provider=_market_provider(),
        news_provider=YFinanceNewsProvider(),
    )
    result = scanner.run(config)
    payload = _serialize(result)
    payload["agent_mode"] = False
    return payload


def _trading_provider() -> TradierTradingProvider:
    try:
        return TradierTradingProvider()
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


def _provider_orders_response(provider: TradierTradingProvider) -> dict:
    try:
        return provider.fetch_orders()
    except requests.HTTPError:
        raise
    except Exception:
        logger.exception("Risk order snapshot failed")
        return {"orders": "null"}


def _provider_portfolio_payload(provider: TradierTradingProvider) -> dict:
    balances = provider.fetch_balances()
    positions = provider.fetch_positions()
    return _build_live_portfolio_payload(balances, positions)


def _quote_for_symbol(symbol: str) -> dict:
    try:
        return _market_provider().fetch_batch_quotes([symbol]).get(symbol, {})
    except Exception:
        logger.exception("Risk quote snapshot failed for %s", symbol)
        return {}


def _risk_validation_for_order(
    provider: TradierTradingProvider,
    *,
    symbol: str,
    side: str,
    quantity: int,
    price: Decimal,
) -> dict:
    orders_response = _provider_orders_response(provider)
    portfolio_payload = _provider_portfolio_payload(provider)
    quote = _quote_for_symbol(symbol)
    return validate_order(
        symbol=symbol,
        side=side,
        quantity=quantity,
        price=price,
        quote=quote,
        orders_response=orders_response,
        portfolio_payload=portfolio_payload,
    )


def _extract_order_id(response: dict) -> str | None:
    order = response.get("order") if isinstance(response, dict) else None
    if isinstance(order, dict):
        return str(order.get("id") or order.get("order_id") or "") or None
    return None


def _normalize_tradier_positions(raw_positions) -> list[dict]:
    if isinstance(raw_positions, dict):
        raw_positions = raw_positions.get("position", [])
    if isinstance(raw_positions, dict):
        raw_positions = [raw_positions]
    if not isinstance(raw_positions, list):
        return []
    return [p for p in raw_positions if isinstance(p, dict)]


def _position_symbol(position: dict) -> str:
    return str(position.get("symbol") or position.get("underlying_symbol") or "").upper()


def _is_option_position(position: dict) -> bool:
    symbol = _position_symbol(position)
    security_type = str(position.get("security_type") or position.get("class") or "").lower()
    return "option" in security_type or len(symbol.replace(" ", "")) > 12


def _cost_basis(position: dict, quantity: float) -> float | None:
    total_cost = _safe_float(position.get("cost_basis"))
    if total_cost is not None:
        return total_cost
    avg_price = _safe_float(position.get("average_price") or position.get("avg_price"))
    if avg_price is not None:
        return avg_price * quantity
    return None


def _build_live_portfolio_payload(balances: dict, positions_response: dict) -> dict:
    balance = balances.get("balances") if isinstance(balances.get("balances"), dict) else {}
    positions = _normalize_tradier_positions(positions_response.get("positions"))

    equity_positions = [p for p in positions if not _is_option_position(p)]
    option_positions = [p for p in positions if _is_option_position(p)]
    symbols = [_position_symbol(p) for p in equity_positions if _position_symbol(p)]
    quotes = {}
    if symbols:
        try:
            quotes = _market_provider().fetch_batch_quotes(symbols)
        except Exception:
            logger.exception("Portfolio quote enrichment failed")
            quotes = {}

    stocks = []
    for position in equity_positions:
        symbol = _position_symbol(position)
        if not symbol:
            continue
        qty = _safe_float(position.get("quantity")) or 0.0
        quote = quotes.get(symbol, {})
        price = _safe_float(quote.get("last")) or _safe_float(position.get("last_price")) or 0.0
        value = qty * price
        cost_total = _cost_basis(position, qty)
        cost = (cost_total / qty) if cost_total is not None and qty else None
        pl = value - cost_total if cost_total is not None else _safe_float(position.get("gain_loss"))
        change = _safe_float(quote.get("change"))
        stocks.append({
            "symbol": symbol,
            "name": quote.get("description") or position.get("description") or symbol,
            "qty": qty,
            "cost": cost,
            "price": price,
            "value": value,
            "pl": pl,
            "todayPL": change * qty if change is not None else None,
        })

    options = []
    for position in option_positions:
        symbol = _position_symbol(position)
        if not symbol:
            continue
        qty = _safe_float(position.get("quantity")) or 0.0
        cost_total = _cost_basis(position, qty)
        price = _safe_float(position.get("last_price")) or _safe_float(position.get("market_price")) or 0.0
        value = _safe_float(position.get("market_value"))
        if value is None:
            value = qty * price * 100
        options.append({
            "symbol": symbol,
            "underlying": position.get("underlying_symbol") or symbol[:6].strip(),
            "qty": qty,
            "mult": _safe_float(position.get("multiplier")) or 100,
            "cost": (cost_total / qty / 100) if cost_total is not None and qty else None,
            "price": price,
            "value": value,
            "pl": value - cost_total if cost_total is not None else _safe_float(position.get("gain_loss")),
            "type": position.get("security_type") or "option",
            "expiry": position.get("expiration_date") or "",
            "strike": _safe_float(position.get("strike")),
        })

    summary = {
        "marketValue": _safe_float(balance.get("market_value")) or _safe_float(balance.get("long_market_value")) or 0.0,
        "unrealizedPL": _safe_float(balance.get("open_pl")) or 0.0,
        "optionsValue": (_safe_float(balance.get("option_long_value")) or 0.0) + (_safe_float(balance.get("option_short_value")) or 0.0),
        "cash": _safe_float(balance.get("total_cash")) or 0.0,
        "nav": _safe_float(balance.get("total_equity")) or _safe_float(balance.get("equity")) or 0.0,
        "todayPL": _safe_float(balance.get("close_pl")) or 0.0,
        "asOf": datetime.now(timezone.utc).isoformat(),
        "accountType": balance.get("account_type"),
        "pendingOrdersCount": _safe_int(balance.get("pending_orders_count")) or 0,
    }

    return {
        "summary": summary,
        "stocks": stocks,
        "options": options,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "tradier": {
            "positions_empty": positions_response.get("positions") in (None, "null"),
        },
    }


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@app.get("/health")
def health():
    return {"status": "ok", "agent_available": _agent_available}


@app.get("/portfolio")
def get_portfolio():
    try:
        provider = _trading_provider()
        return _provider_portfolio_payload(provider)
    except HTTPException:
        raise
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else 502
        raise HTTPException(status_code=status_code, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception:
        logger.exception("Tradier portfolio fetch failed")
        raise HTTPException(status_code=502, detail="Tradier portfolio fetch failed — check server logs")


@app.get("/risk/status")
def get_risk_status():
    try:
        provider = _trading_provider()
        return risk_status(
            portfolio_payload=_provider_portfolio_payload(provider),
            orders_response=_provider_orders_response(provider),
        )
    except HTTPException:
        raise
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else 502
        raise HTTPException(status_code=status_code, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception:
        logger.exception("Risk status failed")
        raise HTTPException(status_code=502, detail="Risk status failed — check server logs")


@app.post("/risk/validate-order")
def validate_equity_order_risk(request: EquityLimitOrderRequest):
    symbol = normalize_ticker(request.symbol)
    if not symbol:
        raise HTTPException(status_code=400, detail="No valid symbol")
    try:
        provider = _trading_provider()
        return _risk_validation_for_order(
            provider,
            symbol=symbol,
            side=request.side,
            quantity=request.quantity,
            price=request.price,
        )
    except HTTPException:
        raise
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else 502
        raise HTTPException(status_code=status_code, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception:
        logger.exception("Risk validation failed")
        raise HTTPException(status_code=502, detail="Risk validation failed — check server logs")


@app.get("/risk/journal")
def get_trade_journal(limit: int = Query(default=25, ge=1, le=200)):
    return {"events": journal_recent(limit)}


@app.post("/risk/kill-switch")
def set_kill_switch(request: KillSwitchRequest):
    try:
        control = risk_control_set("kill_switch", request.enabled, request.reason)
        canceled = []
        if request.enabled and request.cancel_open_orders:
            provider = _trading_provider()
            for order in active_orders(_provider_orders_response(provider)):
                order_id = order.get("id") or order.get("order_id")
                if not order_id:
                    continue
                try:
                    response = provider.cancel_order(order_id)
                    canceled.append(order_id)
                    journal_add(
                        event_type="cancel_order",
                        status="accepted",
                        symbol=order.get("symbol"),
                        order_id=order_id,
                        payload={"source": "kill_switch"},
                        response=response,
                    )
                except Exception as exc:
                    journal_add(
                        event_type="cancel_order",
                        status="failed",
                        symbol=order.get("symbol"),
                        order_id=order_id,
                        reasons=[str(exc)],
                        payload={"source": "kill_switch"},
                    )
        journal_add(
            event_type="kill_switch",
            status="enabled" if request.enabled else "disabled",
            reasons=[request.reason] if request.reason else [],
            payload={"cancel_open_orders": request.cancel_open_orders},
            response=control,
        )
        return {"kill_switch": control, "canceled_order_ids": canceled}
    except HTTPException:
        raise
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else 502
        raise HTTPException(status_code=status_code, detail=str(exc))
    except Exception:
        logger.exception("Kill switch update failed")
        raise HTTPException(status_code=502, detail="Kill switch update failed — check server logs")


@app.post("/scan")
def run_scan(request: ScanRequest):
    try:
        if request.agent:
            if not _agent_available:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Agent mode requires the anthropic package and ANTHROPIC_API_KEY env var. "
                        "Install with: pip install 'anthropic>=0.40'"
                    ),
                )
            providers = dict(
                market_provider=_market_provider(),
                news_provider=YFinanceNewsProvider(),
            )
            scanner = AgentScanner(**providers)
            logger.info("Running agentic scan for %s", request.tickers)
            result = scanner.run(_build_config(request))
            payload = _serialize(result)
            payload["agent_mode"] = request.agent and _agent_available
        else:
            payload = _run_scan_payload(request)

        return payload

    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("Scan failed")
        raise HTTPException(status_code=500, detail="Scan failed — check server logs")


@app.post("/orders/equity")
def place_equity_limit_order(request: EquityLimitOrderRequest):
    """Preview or place a capped Tradier equity limit order."""
    symbol = normalize_ticker(request.symbol)
    if not symbol:
        raise HTTPException(status_code=400, detail="No valid symbol")

    try:
        provider = _trading_provider()
        risk = _risk_validation_for_order(
            provider,
            symbol=symbol,
            side=request.side,
            quantity=request.quantity,
            price=request.price,
        )
        event_type = "preview_order" if request.preview else "submit_order"
        payload = {
            "symbol": symbol,
            "side": request.side,
            "quantity": request.quantity,
            "price": str(request.price),
            "duration": request.duration,
            "preview": request.preview,
        }
        if not risk["allowed"]:
            journal_add(
                event_type=event_type,
                status="rejected",
                symbol=symbol,
                side=request.side,
                quantity=request.quantity,
                price=request.price,
                reasons=risk["reasons"],
                payload=payload,
                response={"risk": risk},
            )
            raise HTTPException(status_code=400, detail={"message": "Order rejected by risk engine", "risk": risk})

        response = provider.place_equity_limit_order(
            symbol=symbol,
            side=request.side,
            quantity=request.quantity,
            price=request.price,
            duration=request.duration,
            preview=request.preview,
            tag=request.tag,
        )
        journal_add(
            event_type=event_type,
            status="accepted",
            symbol=symbol,
            side=request.side,
            quantity=request.quantity,
            price=request.price,
            order_id=_extract_order_id(response),
            payload=payload,
            response={"risk": risk, "tradier": response},
        )
        return {
            "symbol": symbol,
            "side": request.side,
            "quantity": request.quantity,
            "price": float(request.price),
            "type": "limit",
            "duration": request.duration,
            "preview": request.preview,
            "risk": risk,
            "tradier": response,
        }
    except HTTPException:
        raise
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else 502
        raise HTTPException(status_code=status_code, detail=str(exc))
    except Exception:
        logger.exception("Tradier order failed")
        raise HTTPException(status_code=502, detail="Tradier order failed — check server logs")


@app.get("/orders/equity")
def list_equity_orders():
    """Return today's Tradier orders for the configured account."""
    try:
        response = _trading_provider().fetch_orders()
        orders_container = response.get("orders") or {}
        raw_orders = orders_container.get("order", []) if isinstance(orders_container, dict) else []
        if isinstance(raw_orders, dict):
            raw_orders = [raw_orders]
        return {
            "orders": raw_orders if isinstance(raw_orders, list) else [],
            "tradier": response,
        }
    except HTTPException:
        raise
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else 502
        raise HTTPException(status_code=status_code, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception:
        logger.exception("Tradier orders fetch failed")
        raise HTTPException(status_code=502, detail="Tradier orders fetch failed — check server logs")


@app.get("/orders/equity/{order_id}")
def get_equity_order(order_id: int):
    """Return the latest status for one Tradier order."""
    try:
        response = _trading_provider().fetch_order(order_id)
        return {"order": response.get("order", response), "tradier": response}
    except HTTPException:
        raise
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else 502
        raise HTTPException(status_code=status_code, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception:
        logger.exception("Tradier order status fetch failed")
        raise HTTPException(status_code=502, detail="Tradier order status fetch failed — check server logs")


@app.delete("/orders/equity/{order_id}")
def cancel_equity_order(order_id: int):
    """Cancel an open or pending Tradier order."""
    try:
        provider = _trading_provider()
        before = provider.fetch_order(order_id)
        order = before.get("order", before) if isinstance(before, dict) else {}
        response = provider.cancel_order(order_id)
        journal_add(
            event_type="cancel_order",
            status="accepted",
            symbol=order.get("symbol") if isinstance(order, dict) else None,
            side=order.get("side") if isinstance(order, dict) else None,
            quantity=order.get("quantity") if isinstance(order, dict) else None,
            price=order.get("price") if isinstance(order, dict) else None,
            order_id=order_id,
            payload={"order_before": order},
            response=response,
        )
        return {"order_id": order_id, "tradier": response}
    except HTTPException:
        raise
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else 502
        raise HTTPException(status_code=status_code, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception:
        logger.exception("Tradier order cancel failed")
        raise HTTPException(status_code=502, detail="Tradier order cancel failed — check server logs")


@app.put("/orders/equity/{order_id}")
def change_equity_order(order_id: int, request: EquityOrderChangeRequest):
    """Modify a working Tradier limit order while preserving local guardrails."""
    try:
        provider = _trading_provider()
        before = provider.fetch_order(order_id)
        order = before.get("order", before) if isinstance(before, dict) else {}
        response = provider.change_order(
            order_id,
            order_type=request.type,
            duration=request.duration,
            price=request.price,
            tag=request.tag,
        )
        journal_add(
            event_type="modify_order",
            status="accepted",
            symbol=order.get("symbol") if isinstance(order, dict) else None,
            side=order.get("side") if isinstance(order, dict) else None,
            quantity=order.get("quantity") if isinstance(order, dict) else None,
            price=request.price,
            order_id=order_id,
            payload={
                "type": request.type,
                "duration": request.duration,
                "price": str(request.price),
                "order_before": order,
            },
            response=response,
        )
        return {
            "order_id": order_id,
            "type": request.type,
            "duration": request.duration,
            "price": float(request.price),
            "tradier": response,
        }
    except HTTPException:
        raise
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else 502
        raise HTTPException(status_code=status_code, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception:
        logger.exception("Tradier order change failed")
        raise HTTPException(status_code=502, detail="Tradier order change failed — check server logs")


@app.get("/scan/stream")
async def stream_scan(
    request: Request,
    tickers: str = Query(..., min_length=1),
    mode: str = "intraday",
    interval_seconds: int = 120,
    max_top_picks: int = 3,
    output_limit: int = 10,
    include_news: bool = True,
    min_rvol: float = 1.5,
    min_atr: float = 0.50,
    min_volume: int = 500_000,
    min_price: float = 5.00,
):
    cleaned = [normalize_ticker(t) for t in tickers.replace(",", " ").split() if t.strip()]
    if not cleaned:
        raise HTTPException(status_code=400, detail="No valid tickers")

    interval = max(30, interval_seconds)
    scan_request = ScanRequest(
        tickers=cleaned,
        mode=mode,
        max_top_picks=max_top_picks,
        output_limit=output_limit,
        include_news=include_news,
        agent=False,
        gates=GateRequest(
            min_rvol=min_rvol,
            min_atr=min_atr,
            min_volume=min_volume,
            min_price=min_price,
        ),
    )

    async def event_generator():
        yield _sse(
            "status",
            {
                "status": "connected",
                "tickers": cleaned,
                "interval_seconds": interval,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

        while not await request.is_disconnected():
            started = datetime.now(timezone.utc).isoformat()
            try:
                payload = await asyncio.to_thread(_run_scan_payload, scan_request)
                payload["stream"] = {
                    "interval_seconds": interval,
                    "started_at": started,
                    "completed_at": datetime.now(timezone.utc).isoformat(),
                }
                yield _sse("scan", payload)
            except Exception as exc:
                logger.exception("Streaming scan failed")
                yield _sse(
                    "error",
                    {
                        "detail": str(exc) or "Streaming scan failed",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    },
                )

            for _ in range(interval):
                if await request.is_disconnected():
                    break
                await asyncio.sleep(1)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ── AutoTrader session endpoints ──────────────────────────────────────────────

class AutoSessionStartRequest(BaseModel):
    symbols: list[str] | None = None
    scan_interval: int = Field(default=30, ge=10, le=300)
    monitor_interval: int = Field(default=10, ge=5, le=60)
    quantity: int = Field(default=100, ge=1, le=1000)
    min_scalp_score: float = Field(default=70.0, ge=50.0, le=100.0)
    session_start: str = Field(default="09:30", pattern=r"^\d{2}:\d{2}$")
    session_end: str = Field(default="15:55", pattern=r"^\d{2}:\d{2}$")
    paper_mode: bool = True
    min_rvol: float = Field(default=0.5, ge=0.1, le=5.0)
    min_atr: float = Field(default=1.0, ge=0.1, le=20.0)
    trail_amount: float = Field(default=0.40, ge=0.05, le=5.0)
    lunch_pause: bool = False
    loss_cooldown_minutes: int = Field(default=10, ge=0, le=120)


class AutoSessionStopRequest(BaseModel):
    flatten: bool = True


@app.post("/auto/session/start")
async def start_auto_session(request: AutoSessionStartRequest):
    """Start the automated trading session with trailing stop exits."""
    global _autotrader
    if _autotrader is not None and _autotrader._running:
        raise HTTPException(status_code=409, detail="AutoTrader session is already running")

    profit_target, stop_loss = load_trade_targets()

    cfg = load_risk_config()
    symbols = request.symbols or cfg.allowed_symbols or []
    if not symbols:
        raise HTTPException(
            status_code=400,
            detail=(
                "No symbols configured. Either pass symbols[] in the request body "
                "or set RISK_ALLOWED_SYMBOLS env var."
            ),
        )
    symbols = [normalize_ticker(s) for s in symbols if s.strip()]

    try:
        start_time = time.fromisoformat(request.session_start)
        end_time = time.fromisoformat(request.session_end)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid session time: {exc}")

    if request.paper_mode:
        broker = PaperBroker(starting_cash=25_000)
        logger.info("AutoTrader starting in PAPER mode — no real orders will be placed")
    else:
        if os.environ.get("ENABLE_LIVE_AUTOTRADER", "").lower() not in {"1", "true", "yes"}:
            raise HTTPException(
                status_code=403,
                detail=(
                    "Live AutoTrader is disabled. Set ENABLE_LIVE_AUTOTRADER=true "
                    "only after paper validation and risk controls are configured."
                ),
            )
        try:
            broker = _trading_provider()
        except HTTPException:
            raise

    _autotrader = AutoTrader(
        scanner=Scanner(
            market_provider=_market_provider(),
            news_provider=YFinanceNewsProvider(),
        ),
        market_provider=_market_provider(),
        trading_provider=broker,
        symbols=symbols,
        scan_interval=request.scan_interval,
        monitor_interval=request.monitor_interval,
        quantity=request.quantity,
        min_scalp_score=request.min_scalp_score,
        profit_target=profit_target,
        stop_loss=stop_loss,
        session_start=start_time,
        session_end=end_time,
        paper_mode=request.paper_mode,
        min_rvol=request.min_rvol,
        min_atr=request.min_atr,
        trail_amount=Decimal(str(request.trail_amount)),
        lunch_pause=request.lunch_pause,
        loss_cooldown_minutes=request.loss_cooldown_minutes,
    )
    await _autotrader.start()
    return _autotrader.status()


@app.post("/auto/session/stop")
async def stop_auto_session(request: AutoSessionStopRequest):
    """Stop the automated trading session, optionally flattening all open positions."""
    global _autotrader
    if _autotrader is None or not _autotrader._running:
        raise HTTPException(status_code=404, detail="No active AutoTrader session")
    await _autotrader.stop(flatten=request.flatten)
    return _autotrader.status()


@app.get("/auto/session/status")
def get_auto_session_status():
    """Return current AutoTrader session state, active positions, and config."""
    if _autotrader is None:
        return {
            "running": False,
            "active_positions": 0,
            "pending_entries": 0,
            "message": "No session started. POST /auto/session/start to begin.",
        }
    return _autotrader.status()


@app.get("/auto/positions")
def get_auto_positions(status: str | None = None):
    """List auto-traded positions. Optional ?status= filter: pending_fill, active, closed, cancelled."""
    valid = {"pending_fill", "active", "closed", "cancelled", "failed"}
    if status and status not in valid:
        raise HTTPException(status_code=400, detail=f"status must be one of: {valid}")
    return {"positions": auto_position_list(status=status)}


@app.get("/paper/sessions")
def list_paper_sessions(limit: int = Query(default=30, ge=1, le=100)):
    """Return a list of all past paper trading sessions with P&L summary."""
    return {"sessions": paper_session_list(limit=limit)}


@app.get("/paper/sessions/{session_key}/trades")
def get_paper_session_trades(session_key: str):
    """Return all trades for a specific paper trading session."""
    trades = paper_session_trades(session_key)
    return {"session_key": session_key, "trades": trades, "count": len(trades)}


# ── Daily Picks ───────────────────────────────────────────────────────────────

# Tiered watchlist — priority order for intraday scalp selection
_WATCHLIST_TIERS: list[dict] = [
    # Tier S — trade every day (highest priority)
    {"symbol": "NVDA",  "tier": "S", "tier_weight": 4},
    {"symbol": "AMD",   "tier": "S", "tier_weight": 4},
    {"symbol": "PLTR",  "tier": "S", "tier_weight": 4},
    {"symbol": "TSLA",  "tier": "S", "tier_weight": 4},
    {"symbol": "MARA",  "tier": "S", "tier_weight": 4},
    # Tier A — trade on strong setup
    {"symbol": "SOFI",  "tier": "A", "tier_weight": 3},
    {"symbol": "AFRM",  "tier": "A", "tier_weight": 3},
    {"symbol": "HOOD",  "tier": "A", "tier_weight": 3},
    {"symbol": "RKLB",  "tier": "A", "tier_weight": 3},
    {"symbol": "SOUN",  "tier": "A", "tier_weight": 3},
    {"symbol": "ACHR",  "tier": "A", "tier_weight": 3},
    {"symbol": "CRDO",  "tier": "A", "tier_weight": 3},
    {"symbol": "SMCI",  "tier": "A", "tier_weight": 3},
    {"symbol": "SQ",    "tier": "A", "tier_weight": 3},
    {"symbol": "UBER",  "tier": "A", "tier_weight": 3},
    # Tier B — trade on catalyst/news
    {"symbol": "NET",   "tier": "B", "tier_weight": 2},
    {"symbol": "DELL",  "tier": "B", "tier_weight": 2},
    {"symbol": "IONQ",  "tier": "B", "tier_weight": 2},
    {"symbol": "BBAI",  "tier": "B", "tier_weight": 2},
    {"symbol": "SNAP",  "tier": "B", "tier_weight": 2},
    {"symbol": "LYFT",  "tier": "B", "tier_weight": 2},
    {"symbol": "DKNG",  "tier": "B", "tier_weight": 2},
    {"symbol": "IREN",  "tier": "B", "tier_weight": 2},
    {"symbol": "CLSK",  "tier": "B", "tier_weight": 2},
    {"symbol": "HIMS",  "tier": "B", "tier_weight": 2},
    # Tier C — trade on earnings week only
    {"symbol": "PATH",  "tier": "C", "tier_weight": 1},
    {"symbol": "CFLT",  "tier": "C", "tier_weight": 1},
    {"symbol": "GTLB",  "tier": "C", "tier_weight": 1},
    {"symbol": "TWLO",  "tier": "C", "tier_weight": 1},
    {"symbol": "CELH",  "tier": "C", "tier_weight": 1},
    {"symbol": "LUNR",  "tier": "C", "tier_weight": 1},
    {"symbol": "RXRX",  "tier": "C", "tier_weight": 1},
    {"symbol": "OSCR",  "tier": "C", "tier_weight": 1},
    {"symbol": "JOBY",  "tier": "C", "tier_weight": 1},
    {"symbol": "RIVN",  "tier": "C", "tier_weight": 1},
]

_TIER_LABELS = {
    "S": "Trade Every Day",
    "A": "Strong Setup",
    "B": "Catalyst / News",
    "C": "Earnings Week",
}


@app.get("/picks/daily")
def get_daily_picks(
    max_picks: int = Query(default=5, ge=1, le=10),
    max_price: float = Query(default=150.0, ge=1.0),
    min_picks: int = Query(default=3, ge=1, le=10),
):
    """
    Score and rank the tiered watchlist by live price, RVOL, and ATR.
    Returns the top 3–5 stocks for today's intraday session, excluding those
    above max_price (default $150).
    """
    market = _market_provider()
    symbols = [row["symbol"] for row in _WATCHLIST_TIERS]
    tier_map = {row["symbol"]: row for row in _WATCHLIST_TIERS}

    # Fetch live quotes in one batch
    try:
        quotes = market.fetch_batch_quotes(symbols)
    except Exception:
        logger.exception("/picks/daily: quote fetch failed")
        quotes = {}

    # Pull daily ATR and RVOL from yfinance for each symbol
    try:
        import yfinance as yf
        hist_data: dict = {}
        tickers = yf.Tickers(" ".join(symbols))
        for sym in symbols:
            try:
                hist = tickers.tickers[sym].history(period="20d", interval="1d", auto_adjust=True)
                if not hist.empty and len(hist) >= 5:
                    atr_vals = (hist["High"] - hist["Low"]).tail(14).mean()
                    avg_vol = hist["Volume"].tail(20).mean()
                    hist_data[sym] = {
                        "atr": float(round(atr_vals, 2)),
                        "avg_volume": float(avg_vol),
                    }
            except Exception:
                pass
    except ImportError:
        hist_data = {}

    results = []
    excluded = []

    for sym in symbols:
        meta = tier_map[sym]
        quote = quotes.get(sym, {})
        h = hist_data.get(sym, {})

        last = float(quote.get("last") or quote.get("close") or 0)
        volume = float(quote.get("volume") or 0)
        avg_vol = h.get("avg_volume", 0)
        atr = h.get("atr", 0)
        rvol = round(volume / avg_vol, 2) if avg_vol > 0 else 0

        if last <= 0:
            excluded.append({"symbol": sym, "reason": "no_price"})
            continue
        if last > max_price:
            excluded.append({"symbol": sym, "reason": f"price ${last:.2f} > ${max_price:.0f} limit"})
            continue
        if last < 2.0:
            excluded.append({"symbol": sym, "reason": f"price ${last:.2f} too low"})
            continue

        # Composite score: tier is the primary sort, then RVOL + ATR as tiebreakers
        score = (
            meta["tier_weight"] * 10
            + min(rvol, 5.0) * 2          # RVOL up to 5x → +10 pts max
            + min(atr / last * 100, 3.0)   # ATR% up to 3% → +3 pts max
        )

        results.append({
            "symbol":      sym,
            "tier":        meta["tier"],
            "tier_label":  _TIER_LABELS[meta["tier"]],
            "score":       round(score, 2),
            "price":       round(last, 2),
            "rvol":        rvol,
            "atr":         round(atr, 2),
            "atr_pct":     round(atr / last * 100, 2) if last > 0 else 0,
            "volume":      int(volume),
            "avg_volume":  int(avg_vol),
        })

    # Sort by score descending; take top max_picks
    results.sort(key=lambda x: x["score"], reverse=True)
    picks = results[:max_picks]

    # Enrich each pick with recent news headlines via Tavily
    _enrich_picks_with_news(picks)

    return {
        "picks":          picks,
        "pick_count":     len(picks),
        "excluded_count": len(excluded),
        "excluded":       excluded,
        "max_price":      max_price,
        "timestamp":      datetime.now(timezone.utc).isoformat(),
    }


def _fetch_news_for_symbol(symbol: str) -> list[dict]:
    """Fetch up to 3 recent news headlines for a symbol via Tavily REST API."""
    api_key = os.environ.get("TAVILY_API_KEY", "")
    if not api_key:
        return []
    try:
        resp = requests.post(
            "https://api.tavily.com/search",
            json={
                "api_key": api_key,
                "query": f"{symbol} stock news today",
                "search_depth": "basic",
                "max_results": 3,
                "include_answer": False,
            },
            timeout=8,
        )
        resp.raise_for_status()
        data = resp.json()
        return [
            {
                "title":     r.get("title", ""),
                "url":       r.get("url", ""),
                "published": r.get("published_date", ""),
                "snippet":   r.get("content", "")[:200],
            }
            for r in data.get("results", [])
        ]
    except Exception:
        logger.warning("Tavily news fetch failed for %s", symbol)
        return []


def _enrich_picks_with_news(picks: list[dict]) -> None:
    """Fetch news for all picks in parallel and attach to each pick in-place."""
    if not picks:
        return
    with ThreadPoolExecutor(max_workers=len(picks)) as ex:
        futures = {ex.submit(_fetch_news_for_symbol, p["symbol"]): p for p in picks}
        for future in as_completed(futures):
            pick = futures[future]
            try:
                pick["news"] = future.result()
            except Exception:
                pick["news"] = []


@app.get("/picks/plan")
def get_trade_plans(
    symbols: str = Query(..., description="Comma-separated list of symbols"),
    target_gain: float = Query(default=0.50, ge=0.10, le=5.0),
    stop_loss: float   = Query(default=0.25, ge=0.05, le=5.0),
):
    """
    Generate a complete intraday trade plan for each symbol:
    - Yesterday's high / low / close (key levels)
    - Pre-market high / low / current price
    - VWAP zone estimate
    - Entry price (VWAP pullback level)
    - Target and stop prices
    - Step-by-step execution notes
    """
    import math
    sym_list = [s.strip().upper() for s in symbols.split(",") if s.strip()]
    if not sym_list:
        return {"plans": [], "timestamp": datetime.now(timezone.utc).isoformat()}

    market = _market_provider()

    # Fetch live quotes for pre-market data
    try:
        quotes = market.fetch_batch_quotes(sym_list)
    except Exception:
        logger.exception("/picks/plan: quote fetch failed")
        quotes = {}

    plans = []
    for sym in sym_list:
        try:
            import yfinance as yf
            ticker = yf.Ticker(sym)

            # ── Historical OHLCV (last 15 trading days) ───────────────────────
            hist = ticker.history(period="15d", interval="1d", auto_adjust=True)
            if hist.empty or len(hist) < 2:
                plans.append({"symbol": sym, "error": "insufficient history"})
                continue

            prev          = hist.iloc[-2]
            today_hist    = hist.iloc[-1]
            prev_high     = round(float(prev["High"]),  2)
            prev_low      = round(float(prev["Low"]),   2)
            prev_close    = round(float(prev["Close"]), 2)
            prev_volume   = int(prev["Volume"])
            avg_volume_10 = int(hist["Volume"].tail(10).mean())

            # ATR-14 for range context
            highs  = hist["High"].values
            lows   = hist["Low"].values
            closes = hist["Close"].values
            trs = []
            for i in range(1, len(highs)):
                trs.append(max(highs[i] - lows[i],
                               abs(highs[i] - closes[i-1]),
                               abs(lows[i]  - closes[i-1])))
            atr = round(float(sum(trs[-14:]) / min(14, len(trs))), 2) if trs else 0.0

            # ── Pre-market data from live quote ───────────────────────────────
            quote      = quotes.get(sym, {})
            pm_price   = float(quote.get("last") or quote.get("close") or prev_close)
            pm_bid     = float(quote.get("bid") or pm_price)
            pm_ask     = float(quote.get("ask") or pm_price)
            pm_volume  = int(quote.get("volume") or 0)

            # Pre-market high/low approximated from day's open if no dedicated feed
            pm_high    = round(max(pm_price, pm_ask), 2)
            pm_low     = round(min(pm_price, pm_bid), 2)

            # Gap direction
            gap_pct = round((pm_price - prev_close) / prev_close * 100, 2) if prev_close else 0
            gap_dir = "up" if gap_pct > 0.3 else "down" if gap_pct < -0.3 else "flat"

            # ── VWAP zone (typical price of previous day ± ATR buffer) ────────
            # True intraday VWAP accumulates from 9:30; pre-market estimate =
            # yesterday's typical price (HLC/3), adjusted by overnight gap
            typical_prev  = (prev_high + prev_low + prev_close) / 3
            vwap_estimate = round(typical_prev + (pm_price - prev_close) * 0.3, 2)
            vwap_buffer   = round(max(atr * 0.08, 0.08), 2)
            vwap_zone_low  = round(vwap_estimate - vwap_buffer, 2)
            vwap_zone_high = round(vwap_estimate + vwap_buffer, 2)

            # ── Entry level: VWAP pullback ────────────────────────────────────
            # Long bias when pm_price > vwap_estimate
            # Entry = vwap_zone_low (the pullback we're waiting for)
            # Rounded to nearest $0.05 for clean limit order
            raw_entry = vwap_zone_low if pm_price >= vwap_estimate else vwap_zone_high
            entry_price = round(math.floor(raw_entry / 0.05) * 0.05, 2)

            direction   = "long" if pm_price >= vwap_estimate else "short"
            target      = round(entry_price + target_gain, 2) if direction == "long" else round(entry_price - target_gain, 2)
            stop        = round(entry_price - stop_loss,   2) if direction == "long" else round(entry_price + stop_loss, 2)
            rr_ratio    = round(target_gain / stop_loss, 1)

            # ── Key support / resistance levels ───────────────────────────────
            # Nearest round-dollar and half-dollar levels around entry
            def nearby_rounds(price, count=3):
                base = math.floor(price)
                levels = sorted(set(
                    [round(base + i * 0.5, 2) for i in range(-count * 2, count * 2 + 1)]
                ))
                return [l for l in levels if abs(l - price) <= count * 0.5]

            key_levels = sorted(set([
                prev_high, prev_low, prev_close,
                vwap_zone_low, vwap_zone_high,
                *nearby_rounds(entry_price, 2),
            ]))

            # ── Execution notes ───────────────────────────────────────────────
            notes = []
            if abs(gap_pct) > 2:
                notes.append(f"Large {gap_dir} gap ({gap_pct:+.1f}%) — wait for gap fill or continuation confirmation")
            if pm_volume > avg_volume_10 * 0.3:
                notes.append(f"Pre-market volume {pm_volume:,} is elevated — catalyst may be present")
            if atr < 0.50:
                notes.append("ATR under $0.50 — stock may be too quiet for scalping today")
            if direction == "long":
                notes.append(f"Price ${pm_price:.2f} is above VWAP zone — wait for pullback to ${entry_price:.2f}")
                notes.append(f"Entry signal: candle rejection / bounce at ${entry_price:.2f}–${vwap_zone_low:.2f} with slowing volume")
            else:
                notes.append(f"Price ${pm_price:.2f} is below VWAP zone — wait for failed bounce at ${entry_price:.2f}")
                notes.append(f"Entry signal: rejection at ${vwap_zone_high:.2f} with volume drying up")
            notes.append(f"Do NOT trade 9:30–9:45 — watch direction and volume first")
            notes.append(f"Max loss on this trade: ${round(stop_loss * 200, 0):.0f} (200 shares × ${stop_loss:.2f} stop)")

            plans.append({
                "symbol":         sym,
                "direction":      direction,
                "gap_pct":        gap_pct,
                "gap_dir":        gap_dir,

                # Previous day
                "prev_high":      prev_high,
                "prev_low":       prev_low,
                "prev_close":     prev_close,
                "prev_volume":    prev_volume,
                "avg_volume_10d": avg_volume_10,
                "atr":            atr,

                # Pre-market
                "pm_price":       round(pm_price, 2),
                "pm_high":        pm_high,
                "pm_low":         pm_low,
                "pm_volume":      pm_volume,

                # VWAP zone
                "vwap_estimate":   vwap_estimate,
                "vwap_zone_low":   vwap_zone_low,
                "vwap_zone_high":  vwap_zone_high,

                # Trade levels
                "entry_price":    entry_price,
                "target_price":   target,
                "stop_price":     stop,
                "target_gain":    target_gain,
                "stop_loss":      stop_loss,
                "rr_ratio":       rr_ratio,
                "quantity":       200,
                "max_gain_200":   round(target_gain * 200, 2),
                "max_loss_200":   round(stop_loss * 200, 2),

                # Levels list for chart markers
                "key_levels":     key_levels,

                # Notes
                "notes":          notes,
            })

        except Exception as exc:
            logger.exception("/picks/plan: failed for %s", sym)
            plans.append({"symbol": sym, "error": str(exc)})

    return {
        "plans":     plans,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


# ── Screener ──────────────────────────────────────────────────────────────────

class ScreenerRequest(BaseModel):
    tickers: list[str] = Field(min_length=1)
    include_technicals: bool = True


def _build_screener_row(
    ticker: str,
    quote: Dict,
    hist: pd.DataFrame,
    scanner: Scanner,
) -> Dict:
    last = _safe_float(quote.get("last"))
    prevclose = _safe_float(quote.get("prevclose"))

    change = _safe_float(quote.get("change"))
    change_pct = _safe_float(quote.get("change_percentage"))
    if change is None and last is not None and prevclose:
        change = round(last - prevclose, 2)
        change_pct = round((last - prevclose) / prevclose * 100, 2) if prevclose else None

    avg_vol = _safe_int(quote.get("average_volume"))
    volume = _safe_int(quote.get("volume"))
    rvol = round(volume / avg_vol, 2) if volume and avg_vol and avg_vol > 0 else None

    w52h = _safe_float(quote.get("week_52_high"))
    w52l = _safe_float(quote.get("week_52_low"))
    pct_from_52h = round((last - w52h) / w52h * 100, 1) if last and w52h else None
    pct_from_52l = round((last - w52l) / w52l * 100, 1) if last and w52l else None

    bid = _safe_float(quote.get("bid"))
    ask = _safe_float(quote.get("ask"))
    spread = round(ask - bid, 3) if ask and bid else None
    spread_pct = round((ask - bid) / last * 100, 3) if ask and bid and last else None

    rsi = atr = price_vs_9ema = price_vs_20ema = price_vs_50sma = price_vs_200sma = None
    macd_signal = trend = sparkline = None

    if not hist.empty and "Close" in hist.columns and last:
        close = hist["Close"]

        sparkline = [round(float(v), 2) for v in close.tail(30)]

        if len(close) >= 14:
            rsi = round(scanner.compute_rsi(close, 14), 1)
        atr_val = scanner.compute_atr(hist, 14)
        if atr_val:
            atr = round(atr_val, 2)

        if len(close) >= 9:
            price_vs_9ema = scanner.compare_price_to_level(last, scanner.compute_ema(close, 9))
        if len(close) >= 20:
            price_vs_20ema = scanner.compare_price_to_level(last, scanner.compute_ema(close, 20))

        sma50 = scanner.compute_sma(close, 50)
        if sma50:
            price_vs_50sma = scanner.compare_price_to_level(last, sma50)
        sma200 = scanner.compute_sma(close, 200)
        if sma200:
            price_vs_200sma = scanner.compare_price_to_level(last, sma200)

        macd_data = scanner.compute_macd(close)
        if macd_data.get("bearish") is not None:
            macd_signal = "bearish" if macd_data["bearish"] else "bullish"

        # Simple trend: above both 9 EMA and 20 EMA = uptrend
        if price_vs_9ema == "above" and price_vs_20ema == "above":
            trend = "up"
        elif price_vs_9ema == "below" and price_vs_20ema == "below":
            trend = "down"
        else:
            trend = "mixed"

    return {
        "ticker": ticker,
        "description": quote.get("description", ""),
        "price": last,
        "change": change,
        "change_pct": change_pct,
        "volume": volume,
        "avg_volume": avg_vol,
        "rvol": rvol,
        "bid": bid,
        "ask": ask,
        "spread": spread,
        "spread_pct": spread_pct,
        "open": _safe_float(quote.get("open")),
        "high": _safe_float(quote.get("high")),
        "low": _safe_float(quote.get("low")),
        "prevclose": prevclose,
        "week_52_high": w52h,
        "week_52_low": w52l,
        "pct_from_52h": pct_from_52h,
        "pct_from_52l": pct_from_52l,
        "rsi": rsi,
        "atr": atr,
        "price_vs_9ema": price_vs_9ema,
        "price_vs_20ema": price_vs_20ema,
        "price_vs_50sma": price_vs_50sma,
        "price_vs_200sma": price_vs_200sma,
        "macd_signal": macd_signal,
        "trend": trend,
        "sparkline": sparkline,
    }


def _safe_float(v) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _safe_int(v) -> int | None:
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


@app.post("/screener")
def run_screener(request: ScreenerRequest):
    try:
        provider = _market_provider()
        tickers = [normalize_ticker(t) for t in request.tickers if t.strip()]
        if not tickers:
            raise HTTPException(status_code=400, detail="No valid tickers")

        # One batch API call for all live quotes
        try:
            batch = provider.fetch_batch_quotes(tickers)
        except Exception:
            logger.exception("Batch quote fetch failed — falling back to empty")
            batch = {}

        # Parallel historical fetch (needed for RSI, EMAs, ATR, sparkline)
        histories: Dict[str, pd.DataFrame] = {}
        if request.include_technicals:
            def _fetch_hist(t: str):
                return t, provider.fetch_historical_ohlcv(t, 300, "1d")

            with ThreadPoolExecutor(max_workers=min(len(tickers), 12)) as pool:
                future_map = {pool.submit(_fetch_hist, t): t for t in tickers}
                for fut in as_completed(future_map):
                    try:
                        sym, df = fut.result()
                        histories[sym] = df
                    except Exception as exc:
                        sym = future_map[fut]
                        logger.debug("Historical fetch failed for %s: %s", sym, exc)
                        histories[sym] = pd.DataFrame()

        scanner = Scanner(market_provider=provider, news_provider=YFinanceNewsProvider())

        rows = [
            _build_screener_row(t, batch.get(t, {}), histories.get(t, pd.DataFrame()), scanner)
            for t in tickers
        ]

        return {
            "rows": rows,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    except HTTPException:
        raise
    except Exception:
        logger.exception("Screener failed")
        raise HTTPException(status_code=500, detail="Screener failed — check server logs")


# ── DB: Watchlist endpoints ───────────────────────────────────────────────────

class TickerListBody(BaseModel):
    tickers: list[str] = Field(min_length=1)


def _clean_tickers(raw: list[str]) -> list[str]:
    return [normalize_ticker(t) for t in raw if t.strip()]


@app.get("/db/watchlist")
def get_watchlist():
    return {"tickers": watchlist_list()}


@app.post("/db/watchlist")
def add_to_watchlist(body: TickerListBody):
    tickers = _clean_tickers(body.tickers)
    if not tickers:
        raise HTTPException(status_code=400, detail="No valid tickers")
    watchlist_add(tickers)
    return {"tickers": watchlist_list()}


@app.delete("/db/watchlist/{ticker}")
def remove_from_watchlist(ticker: str):
    watchlist_remove(normalize_ticker(ticker))
    return {"tickers": watchlist_list()}


@app.delete("/db/watchlist")
def clear_watchlist():
    watchlist_clear()
    return {"tickers": []}


# ── DB: Screener endpoints ────────────────────────────────────────────────────

@app.get("/db/screener")
def get_screener_tickers():
    return {"tickers": screener_list()}


@app.post("/db/screener")
def add_to_screener(body: TickerListBody):
    tickers = _clean_tickers(body.tickers)
    if not tickers:
        raise HTTPException(status_code=400, detail="No valid tickers")
    screener_add(tickers)
    return {"tickers": screener_list()}


@app.delete("/db/screener/{ticker}")
def remove_from_screener(ticker: str):
    screener_remove(normalize_ticker(ticker))
    return {"tickers": screener_list()}


@app.delete("/db/screener")
def clear_screener():
    screener_clear()
    return {"tickers": []}


@app.put("/db/screener")
def reorder_screener(body: TickerListBody):
    tickers = _clean_tickers(body.tickers)
    screener_reorder(tickers)
    return {"tickers": screener_list()}
