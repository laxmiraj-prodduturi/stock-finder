from __future__ import annotations

import dataclasses
import asyncio
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import asynccontextmanager
from datetime import datetime, time, timedelta, timezone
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
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from api.auth import AUTH_USERNAME, create_token, decode_token, verify_password

from api import (analytics, autopilot_schedule, daily_picks, market_calendar, overview, paper_report, performance,
                 picks_service, universe)
from api.top50 import labels as top50_labels, router as top50_router, service as top50_service, store as top50_store
from api.trade_research import paper as trade_paper, router as trade_research_router, store as trade_research_store
from api.weekly import paper as weekly_paper, router as weekly_router, service as weekly_service, store as weekly_store
from api.radar import router as radar_router, store as radar_store, watch as radar_watch
from api.alpaca import AlpacaData
from api.autotrader import AutoTrader
from api.paper_broker import DEFAULT_STARTING_CASH, PaperBroker
from api.database import (
    init_db,
    watchlist_list, watchlist_add, watchlist_remove, watchlist_clear,
    screener_list, screener_add, screener_remove, screener_clear, screener_reorder,
    journal_add, journal_recent, risk_control_set,
    auto_position_list, auto_position_close,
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
    if _tradier_key:  # holidays and early closes for session detection
        market_calendar.configure(TradierMarketProvider(api_key=_tradier_key)._get)
    scheduler = None
    if autopilot_schedule.enabled():
        scheduler = asyncio.create_task(_autopilot_schedule_loop())
        logger.info("AutoPilot daily paper schedule is on (starts %s ET on trading days)",
                    autopilot_schedule.start_time().strftime("%H:%M"))
    daily_job = None
    if _tradier_key and os.environ.get("ANALYTICS_DAILY", "true").strip().lower() not in {"0", "false", "no"}:
        daily_job = asyncio.create_task(_analytics_daily_loop())
        logger.info("Analytics: daily outcomes + S3 backup run 20 min after each close (bucket: %s)",
                    os.environ.get("BACKUP_S3_BUCKET") or "not set, backup skipped")
    top50_store.init()
    top50_labels.init()
    trade_research_store.init()
    trade_paper.init()
    performance.init()
    weekly_store.init()
    radar_store.init()
    top50_job = None
    if top50_service.schedule_enabled():
        top50_job = asyncio.create_task(top50_router.daily_loop())
        logger.info("Top 50: refresh %s", top50_service.schedule_label())
    top50_labels_job = (asyncio.create_task(top50_router.labels_loop())
                        if top50_labels.schedule_enabled() else None)
    trade_paper_job = asyncio.create_task(trade_research_router.paper_fill_loop())
    trade_auto_job = asyncio.create_task(trade_research_router.auto_paper_loop())
    weekly_research_job = weekly_paper_job = weekly_watch_job = radar_watch_job = radar_worker_job = None
    if radar_watch.enabled():
        radar_watch_job = asyncio.create_task(radar_router.watch_loop())
        radar_worker_job = asyncio.create_task(radar_router.worker_loop())
        logger.info("Research radar: watching holdings, Daily Picks and the Top 50 around the clock")
    if weekly_service.research_enabled():
        weekly_research_job = asyncio.create_task(weekly_router.research_loop())
        logger.info("Weekly Picks: local-model research %s (model %s)",
                    weekly_service.schedule_label(), weekly_router.llm.model())
    if weekly_paper.enabled():
        weekly_paper_job = asyncio.create_task(weekly_router.paper_loop())
        weekly_watch_job = asyncio.create_task(weekly_router.watch_loop())
        logger.info("Weekly Picks: receiving picks at %s and paper trading them", weekly_router.IMPORT_PATH)
    yield
    for task in (scheduler, daily_job, top50_job, top50_labels_job, trade_paper_job, trade_auto_job,
                 weekly_research_job, weekly_paper_job, weekly_watch_job, radar_watch_job, radar_worker_job):
        if task:
            task.cancel()

app = FastAPI(title="Stock Finder API", version="0.1.0", lifespan=lifespan)
app.include_router(top50_router.router)
app.include_router(trade_research_router.router)
app.include_router(weekly_router.router)
app.include_router(radar_router.router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["*"],
)

# ── Auth routes skipped by middleware ─────────────────────────────────────────
_PUBLIC_PATHS = {"/health", "/auth/login", "/auth/logout", "/auth/me"}

# Built React UI, served by the API itself when UI_DIST is set (the Docker
# deploy). On EC2, nginx serves ui/dist instead and UI_DIST is unset.
_UI_DIST = Path(os.environ["UI_DIST"]) if os.environ.get("UI_DIST") else None


def _is_ui_path(path: str) -> bool:
    """The login page and its assets must load before anyone is signed in."""
    if _UI_DIST is None:
        return False
    if path == "/" or path.startswith("/assets/"):
        return True
    name = path.lstrip("/")
    return "/" not in name and (_UI_DIST / name).is_file()  # favicon etc.


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    if os.environ.get("PYTEST_CURRENT_TEST") and os.environ.get("APP_ENV", "").lower() not in {"prod", "production"}:
        return await call_next(request)
    if request.url.path in _PUBLIC_PATHS or _is_ui_path(request.url.path):
        return await call_next(request)
    # The research machine posts its picks with a shared token instead of a login session
    if (request.url.path == weekly_router.IMPORT_PATH or request.url.path in radar_router.TOKEN_PATHS) \
            and weekly_router.import_token_ok(request):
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
    # "daily_picks": trade detected setups from the Daily Picks snapshot (same
    # data and rules as the page); paper-only unless explicitly allowed.
    strategy: Literal["scalp", "daily_picks"] = "scalp"
    risk_dollars: float = Field(default=50.0, ge=1.0, le=5_000.0)
    max_price: float = Field(default=150.0, ge=1.0)
    last_entry: str = Field(default="15:00", pattern=r"^\d{2}:\d{2}$")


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
    picks_mode = request.strategy == "daily_picks"
    if picks_mode and not request.paper_mode and os.environ.get(
            "AUTOPILOT_PICKS_ALLOW_LIVE", "").lower() not in {"1", "true", "yes"}:
        raise HTTPException(
            status_code=403,
            detail=("The daily_picks strategy is paper-only: its setups have not shown an edge in "
                    "backtests. Set AUTOPILOT_PICKS_ALLOW_LIVE=true only after forward/paper "
                    "validation."),
        )
    # daily_picks discovers its own universe; the symbol list is only for scalp
    symbols = request.symbols or cfg.allowed_symbols or (["DAILY_PICKS"] if picks_mode else [])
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
        last_entry = time.fromisoformat(request.last_entry)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid session time: {exc}")

    picks_snapshot = None
    if picks_mode:
        def picks_snapshot():
            # Exactly what /picks/daily computes, minus news/SEC context
            # (context doesn't affect selection or orders)
            return picks_service.build_snapshot(
                market=_market_provider(), alpaca=_alpaca(), max_price=request.max_price,
                risk_dollars=request.risk_dollars, with_context=False,
            )

    if request.paper_mode:
        broker = PaperBroker(starting_cash=DEFAULT_STARTING_CASH)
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
        # The picks snapshot is heavier than a scalp scan; refresh at most once a minute
        scan_interval=max(request.scan_interval, 60) if picks_mode else request.scan_interval,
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
        strategy=request.strategy,
        picks_snapshot=picks_snapshot,
        last_entry_time=last_entry,
    )
    await _autotrader.start()
    return _autotrader.status()


_scheduled_trader = None   # the AutoTrader the schedule started, if any


async def _autopilot_schedule_loop() -> None:
    """See api/autopilot_schedule.py. Checks every 30 s; never raises."""
    global _scheduled_trader
    started_on = None
    retry_after = None
    while True:
        try:
            now = datetime.now(daily_picks.ET)
            running = _autotrader is not None and _autotrader._running
            ours = running and _autotrader is _scheduled_trader
            action = autopilot_schedule.decide(
                now, market_calendar.session_hours(now.date()),
                running=running, ours_running=ours, started_on=started_on)
            if action and action[0] == "start" and (retry_after is None or now >= retry_after):
                try:
                    await start_auto_session(AutoSessionStartRequest(**action[1]))
                    _scheduled_trader = _autotrader
                    started_on, retry_after = now.date(), None
                    journal_add(event_type="auto_schedule", status="started", payload=action[1])
                    logger.info("AutoPilot schedule: started the daily paper session %s", action[1])
                except HTTPException as exc:
                    if exc.status_code == 409:      # someone already started one
                        started_on = now.date()
                    else:
                        retry_after = now + timedelta(minutes=5)
                        logger.error("AutoPilot schedule: start refused (%s): %s", exc.status_code, exc.detail)
            elif action and action[0] == "stop":
                await stop_auto_session(AutoSessionStopRequest(flatten=True))
                journal_add(event_type="auto_schedule", status="stopped", payload={})
                logger.info("AutoPilot schedule: stopped the daily paper session")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("AutoPilot schedule error")
        await asyncio.sleep(30)


async def _analytics_daily_loop() -> None:
    """See api/analytics.py: pick outcomes, daily summary, S3 backup. Checks every 5 min; never raises."""
    done_on, attempts = None, 0
    while True:
        try:
            now = datetime.now(daily_picks.ET)
            if analytics.daily_job_due(now, market_calendar.session_hours(now.date()), done_on):
                if await asyncio.to_thread(analytics.already_done, now.date()):
                    done_on = now.date()
                else:
                    result = await asyncio.to_thread(analytics.run_daily, now.date())
                    attempts += 1
                    # A failed backup is retried at the next two checks, then left for tomorrow
                    if "backup_error" not in result or attempts >= 3:
                        done_on, attempts = now.date(), 0
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Analytics daily job error")
        await asyncio.sleep(300)


@app.get("/overview")
def get_overview():
    """The Overview page: accounts, market, recent trades, schedule, system (api/overview.py)."""
    return overview.build()


@app.get("/performance")
def get_performance():
    """Both $25,000 paper accounts side by side (AutoPilot, Trade Research), plus Claude spend."""
    return performance.build()


@app.get("/auto/paper-report")
def get_paper_report(weeks: int = Query(default=12, ge=1, le=52)):
    """Daily Picks paper results in R, weekly and overall, with the go-live verdict."""
    return paper_report.build(weeks=weeks)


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
    """List auto-traded positions, including execution/reconciliation states."""
    valid = {
        "entry_intent", "pending_fill", "cancel_pending", "protection_pending",
        "active", "exit_pending", "closed", "cancelled", "failed", "attention",
    }
    if status and status not in valid:
        raise HTTPException(status_code=400, detail=f"status must be one of: {valid}")
    return {"positions": auto_position_list(status=status)}


class ResolveAttentionRequest(BaseModel):
    confirm: bool = False
    note: str = Field(default="", max_length=500)


@app.post("/auto/positions/{entry_order_id}/resolve")
def resolve_attention_position(entry_order_id: str, request: ResolveAttentionRequest):
    """Mark an 'attention' position as handled by a person at the broker.

    AutoPilot halts new entries while any position needs attention, because the
    outcome of an exit or protection order is unknown. Check the broker first
    (is the position still held? is an exit order working?), fix it there, then
    call this. It sends no orders; it only closes AutoPilot's record.
    """
    if not request.confirm:
        raise HTTPException(status_code=400, detail="Set confirm=true after checking the position at the broker")
    pos = next(
        (p for p in auto_position_list(status="attention") if p.get("entry_order_id") == entry_order_id),
        None,
    )
    if pos is None:
        raise HTTPException(status_code=404, detail="No position in 'attention' with that entry order id")
    auto_position_close(entry_order_id, reason="manual_resolved")
    result = _autotrader.resolve_attention(entry_order_id) if _autotrader else {"execution_halted": False}
    journal_add(
        event_type="auto_attention_resolved", status="resolved", symbol=pos.get("symbol"),
        order_id=entry_order_id, payload={"note": request.note},
    )
    return {"resolved": entry_order_id, "symbol": pos.get("symbol"), **result}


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
# ── Daily Picks ───────────────────────────────────────────────────────────────
# The whole pipeline lives in api/picks_service.py and is shared with
# AutoPilot's "daily_picks" strategy, so the page and any order use the same
# data and rules.
_WATCHLIST_TIERS = picks_service.WATCHLIST_TIERS
_TIER_LABELS = picks_service.TIER_LABELS

_alpaca_client = None
_alpaca_checked = False


def _alpaca():
    """Alpaca market-data client, or None when ALPACA_API_KEY/SECRET are not set."""
    global _alpaca_client, _alpaca_checked
    if not _alpaca_checked:
        _alpaca_client = AlpacaData.from_env()
        _alpaca_checked = True
        logger.info("Alpaca market data: %s", "enabled" if _alpaca_client else "not configured")
    return _alpaca_client


@app.get("/picks/daily")
def get_daily_picks(
    max_picks: int = Query(default=5, ge=1, le=10),
    max_price: float = Query(default=150.0, ge=1.0),
    min_price: float = Query(default=universe.MIN_PRICE, ge=1.0),
    min_picks: int = Query(default=3, ge=1, le=10),
    min_rvol: float = Query(default=daily_picks.MIN_RVOL_OPEN, ge=0.0, le=10.0),
    source: Literal["auto", "alpaca", "yahoo", "watchlist"] = Query(default="auto"),
    risk_dollars: float = Query(default=daily_picks.DEFAULT_RISK_DOLLARS, ge=1.0, le=10_000.0),
):
    """
    One consistent snapshot: `setups` (setup_detected) and `watchlist` (other
    eligible names by RVOL), each with a plan built from the same data.
    See api/picks_service.py. Fewer than `min_picks` — even zero — is valid.
    """
    snap = picks_service.build_snapshot(
        market=_market_provider(), alpaca=_alpaca(), max_picks=max_picks, max_price=max_price,
        min_price=min_price, min_rvol=min_rvol, source=source, risk_dollars=risk_dollars,
    )
    snap["below_min_picks"] = snap["pick_count"] < min_picks
    snap["timestamp"] = datetime.now(timezone.utc).isoformat()
    return snap


@app.get("/picks/research")
def get_pick_research(symbols: str = Query(..., description="Comma-separated list of symbols")):
    """AI research notes started by /picks/daily (research only, never a trade signal).
    The page polls this while a note is pending."""
    from api import pick_research
    syms = [s.strip().upper() for s in symbols.split(",") if s.strip()][:20]
    return {"notes": {s: pick_research.note_for(s) for s in syms}, "usage": pick_research.usage()}


@app.get("/picks/plan")
def get_trade_plans(
    symbols: str = Query(..., description="Comma-separated list of symbols"),
    target_gain: float | None = Query(default=None, ge=0.05, le=20.0,
                                      description="$ per share; default 2× the stop"),
    stop_loss: float | None = Query(default=None, ge=0.02, le=10.0,
                                    description="$ per share; default 0.25× ATR"),
    risk_dollars: float = Query(default=daily_picks.DEFAULT_RISK_DOLLARS, ge=1.0, le=10_000.0),
):
    """Plans for explicit symbols, built exactly as /picks/daily builds them.
    (The Daily Picks page now gets plans inside /picks/daily.)"""
    sym_list = [s.strip().upper() for s in symbols.split(",") if s.strip()]
    plans = picks_service.plans_for(sym_list, market=_market_provider(), alpaca=_alpaca(),
                                    risk_dollars=risk_dollars, stop_loss=stop_loss,
                                    target_gain=target_gain) if sym_list else []
    return {"plans": plans, "timestamp": datetime.now(timezone.utc).isoformat()}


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


# Mounted last so every API route above takes precedence.
if _UI_DIST is not None and _UI_DIST.is_dir():
    app.mount("/", StaticFiles(directory=_UI_DIST, html=True), name="ui")
