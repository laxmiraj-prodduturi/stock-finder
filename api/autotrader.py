"""
AutoTrader — fully automated intraday scalp trading engine.

Fixed entry risk per trade (configurable via env vars/API):
  AUTO_STOP_LOSS      default $0.50 per share initial stop
  trail_amount        default $0.40 per share trailing stop

Strategies:
  scalp        (default) scan a fixed symbol list with the Scanner's scalp
               score; exits through a broker-held fixed OCO target/stop. The
               former in-process trailing exit is retained only as a legacy
               recovery path because it cannot guarantee protection on outage.
  daily_picks  use the Daily Picks snapshot (api/picks_service.build_snapshot —
               the same data and rules the Daily Picks page shows). Only picks
               in state setup_detected are considered; each is re-checked
               against a fresh quote right before the order (no chasing past
               the plan's limit, not already through the stop, spread, risk
               limits). Exits use the plan's fixed stop and target. Every
               detected setup is journaled (event 'pick_candidate') with the
               decision and reasons. Paper-only unless explicitly allowed.

Trade flow:
  1. Signal loop (every scan_interval seconds, within session window):
       scan configured symbols → qualify scalp candidates → validate risk
       → place entry limit order
  2. Position monitor (every monitor_interval seconds):
       detect filled entries → manage a trailing stop exit
       cancel stale unfilled entries (entry_timeout_seconds)
  3. EOD flat (at session_end ET):
       cancel all open orders → market-close all positions

All events are journaled to the trade_journal table.
All positions are tracked in the auto_position table.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import os
import time as _time
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from api.database import (
    auto_position_cancel,
    auto_position_close,
    auto_position_create,
    auto_position_list,
    auto_position_set_fill,
    auto_position_update_execution,
    journal_add,
    journal_events_since,
    paper_session_create,
    paper_session_close,
    paper_trade_open,
    paper_trade_close,
    paper_trade_close_all_open,
)
from api.analytics import record_position_mark, record_scan_round
from api.market_regime import MarketRegime
from api.risk import compute_exit_prices, load_risk_config, minimal_portfolio, validate_order
from stock_finder import Scanner, ScanConfig, ScanMode
from stock_finder.config import GateConfig, WeightConfig
from stock_finder.data_providers import MarketDataProvider
from stock_finder.model import Bias, TickerOutcome
from stock_finder.providers.news_yfinance import YFinanceNewsProvider
from stock_finder.providers.tradier_provider import TradierTradingProvider

# PaperBroker imported lazily to avoid circular issues; type-hint only here.
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from api.paper_broker import PaperBroker

logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")
_FILLED = {"filled"}
_ACTIVE = {"pending", "open", "partially_filled"}
_TERMINAL_NO_MORE_FILLS = {"filled", "canceled", "cancelled", "expired", "rejected", "error"}
# A market exit whose submission raised may still have reached the broker.
# Wait this long for it to appear in the order list before assuming it did not.
UNCERTAIN_EXIT_GRACE_SECONDS = 60
MAX_EXIT_ATTEMPTS = 3
# Daily Picks safeguards (see AutoTrader._pick_safeguards)
PICKS_SSR_DROP_PCT = 10.0      # Rule 201 triggers at a 10% drop from the prior close
PICKS_MAX_PER_SECTOR = 2
# No penny stocks: the SEC line is $5. AUTOPILOT_MIN_PRICE can raise the floor, never lower it.
PENNY_STOCK_FLOOR = Decimal("5")


def min_entry_price() -> Decimal:
    try:
        configured = Decimal(os.environ.get("AUTOPILOT_MIN_PRICE", "") or PENNY_STOCK_FLOOR)
    except Exception:
        configured = PENNY_STOCK_FLOOR
    return max(PENNY_STOCK_FLOOR, configured)

# Sectors confirmed by research to have reliable intraday momentum + orderly execution.
# ETFs (SPY, QQQ) return sector=None from yfinance and are always allowed.
_ALLOWED_SECTORS = frozenset({
    "Technology",
    "Financial Services",
    "Energy",
    "Industrials",
    "Consumer Cyclical",
    "Communication Services",
    "Basic Materials",
})

# Daily cache keyed by "SYMBOL:YYYY-MM-DD" so it refreshes automatically at midnight ET.
# Stores: {sector, short_pct, earnings_blackout}
_symbol_meta_cache: dict = {}


def _fetch_symbol_meta(symbol: str) -> dict:
    """Fetch sector, short interest %, and earnings proximity from yfinance. Cached daily."""
    today_str = datetime.now(_ET).date().isoformat()
    cache_key = f"{symbol}:{today_str}"
    if cache_key in _symbol_meta_cache:
        return _symbol_meta_cache[cache_key]

    result: dict = {"sector": None, "short_pct": None, "earnings_blackout": False}
    try:
        import yfinance as yf

        tk = yf.Ticker(symbol)
        info = tk.info or {}
        result["sector"] = info.get("sector")
        raw_si = info.get("shortPercentOfFloat")
        result["short_pct"] = float(raw_si) if raw_si is not None else None

        # Earnings proximity check (3-day window)
        try:
            cal = tk.calendar
            today = datetime.now(_ET).date()
            cutoff = today + timedelta(days=3)
            dates: list = []
            if isinstance(cal, dict):
                raw = cal.get("Earnings Date", [])
                dates = raw if isinstance(raw, list) else ([raw] if raw else [])
            elif hasattr(cal, "loc"):
                try:
                    raw = cal.loc["Earnings Date"]
                    dates = raw.tolist() if hasattr(raw, "tolist") else [raw]
                except Exception:
                    dates = []
            for d in dates:
                if d is None:
                    continue
                if hasattr(d, "date"):
                    d = d.date()
                elif isinstance(d, str):
                    try:
                        d = date.fromisoformat(d[:10])
                    except Exception:
                        continue
                if isinstance(d, date) and today <= d <= cutoff:
                    result["earnings_blackout"] = True
                    break
        except Exception:
            pass
    except Exception:
        logger.debug("_fetch_symbol_meta: yfinance lookup failed for %s", symbol)

    _symbol_meta_cache[cache_key] = result
    return result


def _safe_decimal(value) -> Optional[Decimal]:
    try:
        return Decimal(str(value)) if value is not None else None
    except Exception:
        return None


def _extract_order_id(response: dict) -> Optional[str]:
    order = response.get("order") if isinstance(response, dict) else None
    if isinstance(order, dict):
        val = order.get("id") or order.get("order_id")
        return str(val) if val else None
    return None


def _normalize_orders(raw: dict) -> List[dict]:
    container = raw.get("orders") or {}
    orders = container.get("order", []) if isinstance(container, dict) else []
    if isinstance(orders, dict):
        orders = [orders]
    return orders if isinstance(orders, list) else []


def _normalize_positions(raw: dict) -> List[dict]:
    pos = raw.get("positions")
    if pos in (None, "null"):
        return []
    inner = pos.get("position", []) if isinstance(pos, dict) else []
    if isinstance(inner, dict):
        inner = [inner]
    return inner if isinstance(inner, list) else []


class AutoTrader:
    """
    Rule-based intraday scalp trader with fixed dollar P&L targets.

    Start/stop via start() / stop(). All state persists to the database so
    an incomplete session can be reviewed even if the process restarts.
    """

    def __init__(
        self,
        *,
        scanner: Scanner,
        market_provider: MarketDataProvider,
        trading_provider,
        symbols: List[str],
        scan_interval: int = 30,
        monitor_interval: int = 10,
        session_start: time = time(9, 30),
        session_end: time = time(15, 55),
        min_scalp_score: float = 70.0,
        profit_target: Decimal = Decimal("0.50"),
        stop_loss: Decimal = Decimal("0.50"),
        trail_amount: Decimal = Decimal("0.40"),
        quantity: int = 100,
        entry_timeout_seconds: int = 120,
        paper_mode: bool = True,
        min_rvol: float = 0.5,
        min_atr: float = 1.0,
        lunch_pause: bool = False,
        loss_cooldown_minutes: int = 10,
        strategy: str = "scalp",
        picks_snapshot: Optional[Callable[[], dict]] = None,
        last_entry_time: time = time(15, 0),
    ) -> None:
        if strategy not in ("scalp", "daily_picks"):
            raise ValueError(f"unknown strategy {strategy!r}")
        if strategy == "daily_picks" and picks_snapshot is None:
            raise ValueError("daily_picks strategy needs a picks_snapshot function")
        self._strategy = strategy
        self._picks_snapshot = picks_snapshot
        self._last_entry_time = last_entry_time
        # (symbol, setup, trigger, day) already journaled — avoid re-logging
        # the same setup on every cycle
        self._seen_setups: set = set()
        self._last_picks: Optional[dict] = None
        self._scanner = scanner
        self._market = market_provider
        self._broker = trading_provider
        self._symbols = [s.upper() for s in symbols]
        self.scan_interval = scan_interval
        self.monitor_interval = monitor_interval
        self._session_start = session_start
        self._session_end = session_end
        self._min_scalp_score = min_scalp_score
        self._profit_target = profit_target
        self._stop_loss = stop_loss
        self._trail_amount = trail_amount
        self._quantity = quantity
        self._entry_timeout_seconds = entry_timeout_seconds
        self._paper_mode = paper_mode
        self._min_rvol = min_rvol
        self._min_atr = min_atr
        self._lunch_pause = lunch_pause
        self._loss_cooldown_minutes = loss_cooldown_minutes

        self._running = False
        # ET trading date on which the EOD flatten last ran (resets each day so
        # a session left running overnight still flattens on day two)
        self._eod_flattened_on: Optional[date] = None
        # ET trading date → realized P&L of AutoPilot exits that day
        self._realized_by_day: Dict[date, Decimal] = {}
        self._tasks: List[asyncio.Task] = []
        # order_id → {symbol, side, quantity, entry_price, initial_stop, placed_at}
        self._pending_entries: Dict[str, dict] = {}
        self._pending_exits: Dict[str, dict] = {}
        # symbol → trailing stop state (active positions being managed)
        self._trailing_stops: Dict[str, dict] = {}
        self._execution_halted = False
        self._accepting_entries = True
        self._flattening = False
        self._gate_date = datetime.now(_ET).date()
        self._execution_lock = threading.RLock()
        # symbol → UTC datetime when the loss cooldown expires
        self._loss_cooldowns: Dict[str, datetime] = {}
        # Paper mode: session key for grouping trades in DB
        self._session_key: Optional[str] = None
        # Market regime filter — four-layer directional gate
        self._regime = MarketRegime(cache_ttl=60)

    # ── Public interface ──────────────────────────────────────────────────────

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        # Order matters: restore pending entries and still-held positions
        # before anything else touches the DB, so a restart never leaves a
        # live position without its trailing stop.
        self._recover_orphan_entries()
        self._reconcile_pending()
        self._restore_active_positions()
        self._restore_pending_exits()
        self._restore_attention_positions()
        self._seed_realized_today()
        if self._paper_mode:
            self._session_key = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
            paper_session_create(
                self._session_key,
                self._symbols,
                config={
                    "profit_target": str(self._profit_target),
                    "stop_loss": str(self._stop_loss),
                    "quantity": self._quantity,
                    "min_scalp_score": self._min_scalp_score,
                    "min_rvol": self._min_rvol,
                },
            )
            logger.info("Paper session created: %s", self._session_key)
        journal_add(
            event_type="auto_session",
            status="started",
            payload={
                "strategy": self._strategy,
                "symbols": self._symbols,
                "profit_target": str(self._profit_target),
                "stop_loss": str(self._stop_loss),
                "quantity": self._quantity,
                "paper_mode": self._paper_mode,
            },
        )
        logger.info(
            "AutoTrader started — symbols=%s profit_target=$%s stop_loss=$%s qty=%s paper=%s",
            self._symbols, self._profit_target, self._stop_loss, self._quantity, self._paper_mode,
        )
        self._tasks = [
            asyncio.create_task(self._signal_loop(), name="auto_signal_loop"),
            asyncio.create_task(self._position_monitor(), name="auto_position_monitor"),
        ]

    async def stop(self, flatten: bool = True) -> None:
        self._running = False
        for t in self._tasks:
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        if flatten:
            await asyncio.to_thread(self._flatten_all_sync, "manual_stop")
        if self._paper_mode and self._session_key:
            paper_session_close(self._session_key)
        journal_add(
            event_type="auto_session",
            status="stopped",
            payload={"flatten": flatten},
        )
        logger.info("AutoTrader stopped (flatten=%s)", flatten)

    def status(self) -> dict:
        active = (
            auto_position_list(status="active")
            + auto_position_list(status="protection_pending")
        )
        pending = auto_position_list(status="pending_fill")
        result: dict = {
            "running": self._running,
            "strategy": self._strategy,
            "last_picks_snapshot": self._last_picks,
            "symbols": self._symbols,
            "session_start": self._session_start.isoformat(),
            "session_end": self._session_end.isoformat(),
            "within_session": self._is_within_session(),
            "profit_target": str(self._profit_target),
            "stop_loss": str(self._stop_loss),
            "quantity": self._quantity,
            "min_scalp_score": self._min_scalp_score,
            "min_rvol": self._min_rvol,
            "min_atr": self._min_atr,
            "active_positions": len(active),
            "pending_entries": len(pending),
            "pending_exits": len(self._pending_exits),
            "execution_halted": self._execution_halted,
            "eod_flattened": self._eod_flattened_on == datetime.now(_ET).date(),
            "day_pnl": str(round(self._day_pnl(), 2)),
            "lunch_pause_active": self._lunch_pause and self._is_lunch_chop(),
            "lunch_pause_enabled": self._lunch_pause,
            "trail_amount": str(self._trail_amount),
            "paper_mode": self._paper_mode,
            "active_trailing_stops": {
                sym: {
                    "entry_price": str(ts["entry_price"]),
                    "watermark":   str(ts["watermark"]),
                    "stop_level":  str(ts["stop_level"]),
                    "side":        ts["side"],
                    "quantity":    ts["quantity"],
                    "target":      str(ts["target"]) if ts.get("target") is not None else None,
                    "trailing":    ts.get("trail", self._trail_amount) is not None,
                    "est_pnl":     str(round(
                        (ts["watermark"] - ts["entry_price"]) * ts["quantity"]
                        if ts["side"] == "buy"
                        else (ts["entry_price"] - ts["watermark"]) * ts["quantity"],
                        2,
                    )),
                }
                for sym, ts in self._trailing_stops.items()
            },
            "loss_cooldowns": {
                sym: {
                    "expires_at": expires.isoformat(),
                    "seconds_remaining": max(0, int((expires - datetime.now(timezone.utc)).total_seconds())),
                }
                for sym, expires in self._loss_cooldowns.items()
                if expires > datetime.now(timezone.utc)
            },
            "loss_cooldown_minutes": self._loss_cooldown_minutes,
            "paper_session_key": self._session_key,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        if self._paper_mode and self._session_key:
            result["paper_stats"] = self._db_paper_stats()
        try:
            result["market_regime"] = self._regime.get_regime().to_dict()
        except Exception:
            result["market_regime"] = None
        return result

    # ── Loops ─────────────────────────────────────────────────────────────────

    async def _signal_loop(self) -> None:
        while self._running:
            try:
                self._refresh_daily_gate()
                if not self._is_within_session():
                    logger.debug("AutoTrader: outside session window — signal loop idle")
                elif self._execution_halted:
                    logger.error("AutoTrader: execution is halted — no new entries until reconciliation")
                elif self._lunch_pause and self._is_lunch_chop():
                    logger.debug("AutoTrader: lunch pause (11:30–13:30 ET) — no new entries")
                elif self._strategy == "daily_picks":
                    await asyncio.to_thread(self._picks_cycle)
                else:
                    await asyncio.to_thread(self._scan_and_trade)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("AutoTrader signal loop error")
            await asyncio.sleep(self.scan_interval)

    async def _position_monitor(self) -> None:
        while self._running:
            try:
                await self._eod_check()
                if self._paper_mode and hasattr(self._broker, "tick"):
                    # Simulate fills against live prices before checking order statuses
                    await asyncio.to_thread(self._broker.tick, self._market)
                await asyncio.to_thread(self._check_fills_and_place_exits)
                await asyncio.to_thread(self._reconcile_exits)
                await asyncio.to_thread(self._update_trailing_stops)
                await asyncio.to_thread(self._expire_stale_entries)
                self._maybe_clear_execution_halt()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("AutoTrader position monitor error")
            await asyncio.sleep(self.monitor_interval)

    def _refresh_daily_gate(self) -> None:
        """Re-open the normal entry gate on a new ET trading date."""
        today = datetime.now(_ET).date()
        if today == self._gate_date:
            return
        self._gate_date = today
        self._flattening = False
        self._accepting_entries = True
        self._eod_flattened_on = None
        self._maybe_clear_execution_halt()

    def _maybe_clear_execution_halt(self) -> None:
        """Clear transient halts only after all execution state is reconciled."""
        if not self._execution_halted:
            return
        try:
            attention = auto_position_list(status="attention")
        except Exception:
            return
        unsafe = any(
            not ts.get("broker_protected") and not ts.get("exit_submitted")
            for ts in self._trailing_stops.values()
        )
        if not attention and not unsafe and not self._pending_entries and not self._pending_exits:
            self._execution_halted = False

    # ── Signal → Entry ────────────────────────────────────────────────────────

    def _scan_and_trade(self) -> None:
        # ── Market regime gate ────────────────────────────────────────────────
        regime = self._regime.get_regime()
        if regime.stand_down:
            logger.info(
                "AutoTrader: STAND-DOWN — VIX=%.1f, no new entries this cycle",
                regime.vix or 0,
            )
            journal_add(
                event_type="auto_scan_cycle",
                status="skipped",
                reasons=[f"Market stand-down: {'; '.join(regime.reasons)}"],
                payload={"regime": regime.to_dict()},
            )
            return

        # ── ORB warm-up gate: wait until 10:00 AM ET for opening-range resolution ─
        now_et = datetime.now(_ET)
        if now_et.time() < time(10, 0):
            logger.info(
                "AutoTrader: pre-ORB window (before 10:00 ET) — holding off scanning, regime=%s",
                regime.bias,
            )
            journal_add(
                event_type="auto_scan_cycle",
                status="waiting",
                reasons=["Waiting for 10:00 AM ET opening range to resolve"],
                payload={"current_et": now_et.strftime("%H:%M"), "regime": regime.bias},
            )
            return

        logger.info(
            "AutoTrader: scanning %d symbols | regime=%s | SPY=%s SMA200=%s | VIX=%.1f(%s) | ORB=%s | EMA=%s",
            len(self._symbols),
            regime.bias,
            regime.spy_price or "n/a", regime.spy_sma200 or "n/a",
            regime.vix or 0, regime.vix_regime,
            regime.orb_bias, regime.spy_ema_slope or "n/a",
        )

        cfg = ScanConfig(
            basket=self._symbols,
            mode=ScanMode.INTRADAY,
            max_top_picks=len(self._symbols),
            output_limit=len(self._symbols),
            include_news=False,
            gates=GateConfig(min_rvol=self._min_rvol, min_atr=self._min_atr, min_volume=2_000_000, min_price=10.0),
            weights=WeightConfig(volume=0.35, technical=0.45, catalyst=0.20),
        )
        result = self._scanner.run(cfg)

        candidates = 0
        skipped_regime = 0
        skipped_no_setup = []

        for outcome in result.top_picks:
            scalp = outcome.scalp
            # Regime directional filter: only block conflicting direction, allow NEUTRAL through
            if regime.bias == "LONG" and outcome.bias == Bias.SHORT:
                skipped_regime += 1
                logger.info(
                    "AutoTrader: %s SHORT signal skipped — regime is LONG-only",
                    outcome.ticker,
                )
                continue
            if regime.bias == "SHORT" and outcome.bias == Bias.LONG:
                skipped_regime += 1
                logger.info(
                    "AutoTrader: %s LONG signal skipped — regime is SHORT-only",
                    outcome.ticker,
                )
                continue

            # Log why stocks without setups are being passed over
            if not outcome.gate_pass:
                skipped_no_setup.append(f"{outcome.ticker}(gate_fail)")
            elif scalp is None or scalp.action != "scalp_candidate":
                action = scalp.action if scalp else "no_scalp"
                score = scalp.score if scalp else 0
                inv = scalp.invalidations[:1] if scalp and scalp.invalidations else []
                skipped_no_setup.append(
                    f"{outcome.ticker}({action},score={score:.0f}{',' + inv[0] if inv else ''})"
                )
            else:
                candidates += 1
                try:
                    self._process_outcome(outcome)
                except Exception:
                    logger.exception("AutoTrader: error processing %s", outcome.ticker)

        logger.info(
            "AutoTrader: scan done — %d symbols | %d candidates | %d regime-filtered | %d no-setup",
            len(result.top_picks), candidates, skipped_regime, len(skipped_no_setup),
        )
        if skipped_no_setup:
            logger.info("AutoTrader: no-setup: %s", "  ".join(skipped_no_setup[:15]))

        journal_add(
            event_type="auto_scan_cycle",
            status="completed",
            payload={
                "scanned": len(result.top_picks),
                "candidates": candidates,
                "regime_filtered": skipped_regime,
                "no_setup": len(skipped_no_setup),
                "regime_bias": regime.bias,
                "orb_bias": regime.orb_bias,
                "details": skipped_no_setup[:10],
            },
        )

    def _process_outcome(self, outcome: TickerOutcome) -> None:
        if not self._is_tradeable(outcome):
            return

        symbol = outcome.ticker
        quote = self._market.fetch_premarket_snapshot(symbol)
        ask = _safe_decimal(quote.get("ask"))
        bid = _safe_decimal(quote.get("bid"))

        if outcome.bias == Bias.LONG:
            if ask is None:
                logger.debug("AutoTrader: no ask price for %s", symbol)
                return
            side = "buy"
            entry_price = ask
        else:
            if bid is None:
                logger.debug("AutoTrader: no bid price for %s", symbol)
                return
            side = "sell_short"
            entry_price = bid

        _, initial_stop = compute_exit_prices(
            entry_price, outcome.bias.value, self._profit_target, self._stop_loss
        )

        # AutoPilot's own daily loss limit: realized exits today plus the
        # unrealized P&L of positions it is holding right now.
        max_loss = Decimal(str(abs(load_risk_config().max_daily_loss)))
        day_pnl = self._day_pnl()
        if day_pnl <= -max_loss:
            logger.info("AutoTrader: daily loss limit hit (%s) — no new entries", day_pnl)
            journal_add(
                event_type="auto_entry_rejected",
                status="rejected",
                symbol=symbol,
                side=side,
                reasons=[f"AutoPilot day P&L {day_pnl:.2f} breached max loss -{max_loss:.2f}"],
            )
            return

        # Validate against risk engine before touching the broker
        try:
            orders_resp = self._broker.fetch_orders()
            balances = self._broker.fetch_balances()
            positions_resp = self._broker.fetch_positions()
        except Exception:
            logger.exception("AutoTrader: could not fetch broker state for risk check on %s", symbol)
            return

        portfolio = minimal_portfolio(balances, positions_resp)
        risk = validate_order(
            symbol=symbol,
            side=side,
            quantity=self._quantity,
            price=entry_price,
            quote={
                "bid": float(bid or 0),
                "ask": float(ask or 0),
                "volume": outcome.signals.avg_daily_volume or 0,
            },
            orders_response=orders_resp,
            portfolio_payload=portfolio,
            held_symbols=set(self._trailing_stops),
        )

        if not risk["allowed"]:
            logger.info("AutoTrader: risk rejected %s — %s", symbol, risk["reasons"])
            journal_add(
                event_type="auto_entry_rejected",
                status="rejected",
                symbol=symbol,
                side=side,
                quantity=self._quantity,
                price=entry_price,
                reasons=risk["reasons"],
                payload={
                    "scalp_score": outcome.scalp.score if outcome.scalp else None,
                    "bias": outcome.bias.value,
                },
            )
            return

        self._place_entry(symbol, side, entry_price, initial_stop)

    def _place_entry(
        self,
        symbol: str,
        side: str,
        entry_price: Decimal,
        initial_stop: Decimal,
        quantity: Optional[int] = None,
        exit_plan: Optional[dict] = None,
    ) -> Optional[str]:
        """Serialize broker entry mutations against flatten/reconciliation."""
        with self._execution_lock:
            if not self._accepting_entries or self._execution_halted:
                logger.warning("AutoTrader: entry blocked by execution gate for %s", symbol)
                return None
            floor = min_entry_price()
            if Decimal(str(entry_price)) < floor:
                # Last line of defence for every strategy, whatever the caller checked
                logger.warning("AutoTrader: %s entry %s below the $%s floor — refused", symbol, entry_price, floor)
                journal_add(event_type="auto_entry_blocked", status="refused", symbol=symbol, side=side,
                            price=entry_price, reasons=[f"price below the ${floor} minimum (no penny stocks)"])
                return None
            return self._place_entry_locked(
                symbol, side, entry_price, initial_stop,
                quantity=quantity, exit_plan=exit_plan,
            )

    def _place_entry_locked(
        self,
        symbol: str,
        side: str,
        entry_price: Decimal,
        initial_stop: Decimal,
        quantity: Optional[int] = None,
        exit_plan: Optional[dict] = None,
    ) -> Optional[str]:
        """exit_plan: {"stop_d", "target_d"} (Decimal $/share) for a fixed
        stop/target exit; None → the scalp strategy's trailing stop."""
        qty = int(quantity or self._quantity)
        entry_tag = f"autopilot:{uuid.uuid4().hex}:entry"
        journal_add(
            event_type="auto_entry_intent", status="created", symbol=symbol,
            side=side, quantity=qty, price=entry_price,
            payload={"entry_tag": entry_tag, "strategy": self._strategy},
        )
        try:
            response = self._broker.place_equity_limit_order(
                symbol=symbol,
                side=side,
                quantity=qty,
                price=entry_price,
                duration="day",
                preview=False,
                tag=entry_tag,
            )
        except Exception as exc:
            logger.exception("AutoTrader: entry order placement failed for %s", symbol)
            journal_add(
                event_type="auto_entry_order",
                status="failed",
                symbol=symbol,
                side=side,
                quantity=qty,
                price=entry_price,
                reasons=[str(exc)],
            )
            return None

        order_id = _extract_order_id(response)
        if not order_id:
            logger.warning("AutoTrader: no order_id returned for %s: %s", symbol, response)
            return None

        sgn = 1 if side == "buy" else -1
        planned_target = (entry_price + sgn * exit_plan["target_d"]) if exit_plan else None
        self._pending_entries[order_id] = {
            "symbol": symbol,
            "side": side,
            "quantity": qty,
            "entry_price": entry_price,
            "initial_stop": initial_stop,
            "exit_plan": exit_plan,
            "placed_at": datetime.now(timezone.utc),
            "entry_tag": entry_tag,
            "cancel_requested": False,
        }
        try:
            auto_position_create(
                symbol=symbol,
                side=side,
                quantity=qty,
                entry_order_id=order_id,
                # daily_picks: absolute planned target; scalp: the trail amount
                profit_target=str(planned_target if exit_plan else self._trail_amount),
                stop_price=str(initial_stop),
                strategy=self._strategy,
                exit_style="broker_oco",
            )
        except Exception as exc:
            # The broker may already own the order. Halt entries, request cancel,
            # and keep it in memory so cancel/fill reconciliation still runs.
            self._execution_halted = True
            logger.exception("AutoTrader: durable entry record failed for %s", order_id)
            try:
                self._broker.cancel_order(order_id)
                self._pending_entries[order_id]["cancel_requested"] = True
            except Exception:
                logger.exception("AutoTrader: rollback cancel failed for %s", order_id)
            journal_add(
                event_type="auto_entry_order", status="attention", symbol=symbol,
                side=side, quantity=qty, order_id=order_id,
                reasons=[f"Durable record failed: {exc}"],
                payload={"entry_tag": entry_tag}, response=response,
            )
            return order_id
        journal_add(
            event_type="auto_entry_order",
            status="accepted",
            symbol=symbol,
            side=side,
            quantity=qty,
            price=entry_price,
            order_id=order_id,
            payload={
                "strategy": self._strategy,
                "trail_amount": None if exit_plan else str(self._trail_amount),
                "initial_stop": str(initial_stop),
                "planned_target": str(planned_target) if planned_target is not None else None,
            },
            response=response,
        )
        logger.info(
            "AUTO ENTRY ▶ %s %s x%s @ %s | %s initial_stop=%s | id=%s",
            side.upper(), symbol, qty, entry_price,
            f"target={planned_target}" if exit_plan else f"trail=${self._trail_amount}",
            initial_stop, order_id,
        )
        return order_id

    # ── Fill detection → trailing stop init ──────────────────────────────────

    def _check_fills_and_place_exits(self) -> None:
        # Include any pending_fill positions from the DB (recovers after restart)
        db_pending = auto_position_list(status="pending_fill") + auto_position_list(status="cancel_pending")
        order_ids = set(self._pending_entries.keys())
        for pos in db_pending:
            oid = pos.get("entry_order_id")
            if oid and oid not in order_ids:
                initial_stop = _safe_decimal(pos.get("stop_price") or "0") or Decimal("0")
                self._pending_entries[oid] = {
                    "symbol": pos["symbol"],
                    "side": pos["side"],
                    "quantity": pos["quantity"],
                    "entry_price": _safe_decimal(pos.get("fill_price") or "0") or Decimal("0"),
                    "initial_stop": initial_stop,
                    "planned_stop": initial_stop,
                    "planned_target": _safe_decimal(pos.get("profit_target")),
                    "strategy": pos.get("strategy") or "scalp",
                    "cancel_requested": pos.get("status") == "cancel_pending",
                    "placed_at": datetime.now(timezone.utc),
                }
                order_ids.add(oid)

        if not order_ids:
            return

        try:
            orders_response = self._broker.fetch_orders()
        except Exception:
            logger.exception("AutoTrader: could not fetch orders for fill check")
            return

        orders_by_id = {
            str(o.get("id") or ""): o
            for o in _normalize_orders(orders_response)
        }

        for order_id in list(order_ids):
            order = orders_by_id.get(order_id)
            if order is None:
                continue
            status = str(order.get("status", "")).lower()
            entry = self._pending_entries.get(order_id)
            if entry is None:
                continue

            requested_qty = int(entry["quantity"])
            raw_exec = order.get("exec_quantity")
            executed_qty = int(float(raw_exec or (requested_qty if status == "filled" else 0)))

            # A partial fill is a real position but OTOCO children are not released
            # until a complete fill. Freeze the quantity by cancelling the remainder;
            # only protect it after the broker reports a terminal entry state.
            if status == "partially_filled":
                if not entry.get("cancel_requested"):
                    try:
                        self._broker.cancel_order(order_id)
                        entry["cancel_requested"] = True
                        auto_position_update_execution(
                            order_id, status="cancel_pending", filled_quantity=executed_qty,
                        )
                    except Exception as exc:
                        self._execution_halted = True
                        auto_position_update_execution(
                            order_id, status="attention", filled_quantity=executed_qty,
                            last_error=f"partial-fill cancellation failed: {exc}",
                        )
                        logger.exception("AutoTrader: partial-fill cancel failed for %s", order_id)
                continue

            if status not in _TERMINAL_NO_MORE_FILLS:
                continue

            if executed_qty <= 0:
                auto_position_cancel(order_id)
                self._pending_entries.pop(order_id, None)
                continue

            fill_price = _safe_decimal(
                order.get("avg_fill_price") or order.get("price")
            ) or entry["entry_price"]

            symbol = entry["symbol"]
            side = entry["side"]
            quantity = executed_qty
            initial_stop = entry["initial_stop"]
            exit_plan = entry.get("exit_plan")
            if exit_plan is None and entry.get("strategy") == "daily_picks":
                planned_entry = _safe_decimal(order.get("price")) or entry.get("entry_price")
                planned_stop = entry.get("planned_stop")
                planned_target = entry.get("planned_target")
                if planned_entry and planned_stop and planned_target:
                    exit_plan = {
                        "stop_d": abs(planned_entry - planned_stop),
                        "target_d": abs(planned_target - planned_entry),
                    }
            sgn = 1 if side == "buy" else -1
            if exit_plan:
                # Fixed stop/target measured from the actual fill
                initial_stop = fill_price - sgn * exit_plan["stop_d"]
                target = fill_price + sgn * exit_plan["target_d"]
            else:
                # Execution correctness takes priority over an in-process trail:
                # both exits live at the broker as an OCO bracket.
                initial_stop = fill_price - sgn * self._stop_loss
                target = fill_price + sgn * self._profit_target

            exit_side = "sell" if side == "buy" else "buy_to_cover"
            exit_tag = f"autopilot:{order_id}:exit"
            try:
                protection = self._broker.place_oco_exit(
                    symbol=symbol,
                    side=exit_side,
                    quantity=quantity,
                    profit_price=target,
                    stop_price=initial_stop,
                    duration="day",
                    tag=exit_tag,
                )
                protection_id = _extract_order_id(protection)
                if not protection_id:
                    raise RuntimeError("broker accepted OCO without returning an order id")
            except Exception as exc:
                # A filled but unprotected position is an emergency. Halt entries
                # and submit a market exit; retain state until that exit is filled.
                self._execution_halted = True
                logger.exception("AutoTrader: broker protection failed for %s", symbol)
                auto_position_update_execution(
                    order_id, fill_price=str(fill_price), filled_quantity=quantity,
                    last_error=f"OCO failed: {type(exc).__name__}",
                )
                # Track the unprotected position so every later path (uncertain
                # exit lookup, flatten, P&L) sees it.
                ts = {
                    "entry_price": fill_price, "watermark": fill_price,
                    "stop_level": initial_stop, "initial_stop": initial_stop,
                    "side": side, "quantity": quantity, "entry_order_id": order_id,
                    "trail": None, "target": target, "broker_protected": False,
                }
                self._trailing_stops[symbol] = ts
                self._pending_entries.pop(order_id, None)
                self._exit_trailing_stop(symbol, ts, fill_price, reason="protection_failed")
                continue

            # Broker-protected position state. Quote monitoring is informational;
            # the OCO is the authoritative stop/target mechanism.
            self._trailing_stops[symbol] = {
                "entry_price": fill_price,
                "watermark": fill_price,
                "stop_level": initial_stop,
                "initial_stop": initial_stop,
                "side": side,
                "quantity": quantity,
                "entry_order_id": order_id,
                "trail": None,
                "target": target,
                "broker_protected": True,
                "exit_tag": exit_tag,
                "protection_order_id": protection_id,
                "protection_submitted_at": datetime.now(timezone.utc),
                "protection_confirmed": False,
            }

            auto_position_set_fill(
                order_id, fill_price=str(fill_price), exit_order_id=protection_id,
                filled_quantity=quantity, protected_quantity=quantity, exit_tag=exit_tag,
            )
            auto_position_update_execution(order_id, status="protection_pending")

            if self._paper_mode and self._session_key:
                try:
                    paper_trade_open(
                        session_key=self._session_key,
                        symbol=symbol,
                        side=side,
                        quantity=quantity,
                        entry_order_id=order_id,
                        entry_price=str(fill_price),
                        profit_target=str(target if target is not None else self._trail_amount),
                        stop_price=str(initial_stop),
                    )
                except Exception:
                    logger.exception("Failed to record paper trade open for %s", symbol)

            journal_add(
                event_type="auto_entry_filled",
                status="filled",
                symbol=symbol,
                side=side,
                quantity=quantity,
                price=fill_price,
                order_id=order_id,
                payload={
                    "fill_price": str(fill_price),
                    "initial_stop": str(initial_stop),
                    "target": str(target) if target is not None else None,
                    "trail_amount": None,
                    "broker_protected": True,
                },
            )
            logger.info(
                "AUTO FILLED ▶ %s %s x%s @ %s | stop=%s %s",
                side.upper(), symbol, quantity, fill_price, initial_stop,
                f"target={target} broker-OCO",
            )
            del self._pending_entries[order_id]

    def _reconcile_exits(self) -> None:
        """Close local state only after the broker reports an actual exit fill."""
        if not self._trailing_stops and not self._pending_exits:
            return
        try:
            orders = _normalize_orders(self._broker.fetch_orders())
        except Exception:
            logger.exception("AutoTrader: could not reconcile exit orders")
            return

        self._resolve_uncertain_exits(orders)

        # Broker OCO exits are correlated by their unique tag.
        for symbol, ts in list(self._trailing_stops.items()):
            tag = ts.get("exit_tag")
            protection_id = str(ts.get("protection_order_id") or "")
            if not tag:
                continue
            # A replacement market exit is already being tracked. Never submit
            # another exit from the old OCO's terminal status.
            if ts.get("exit_submitted") or ts.get("exit_uncertain") or ts.get("oco_cancel_expected"):
                continue
            filled = next(
                (
                    o for o in orders
                    if str(o.get("status", "")).lower() == "filled"
                    and (
                        o.get("tag") == tag
                        or str(o.get("parent_id") or "") == protection_id
                        or str(o.get("id") or "") == protection_id
                    )
                ),
                None,
            )
            if filled is not None:
                # OCO exec_quantity/avg_fill_price are cumulative for that leg;
                # do not add the previously observed partial snapshot again.
                final_ts = dict(ts)
                final_ts.pop("pnl_base", None)
                final_ts.pop("exited_base", None)
                self._finalize_confirmed_exit(symbol, final_ts, filled)
                continue
            related = [
                o for o in orders
                if o.get("tag") == tag
                or str(o.get("parent_id") or "") == protection_id
                or str(o.get("id") or "") == protection_id
            ]
            partial = next(
                (o for o in related if str(o.get("status", "")).lower() == "partially_filled"),
                None,
            )
            if partial is not None:
                exited = int(float(partial.get("exec_quantity") or 0))
                ts["exit_exec_quantity"] = exited
                partial_price = _safe_decimal(
                    partial.get("avg_fill_price") or partial.get("last_fill_price")
                )
                if partial_price is not None:
                    move = (
                        partial_price - ts["entry_price"]
                        if ts["side"] == "buy"
                        else ts["entry_price"] - partial_price
                    )
                    ts["pnl_base"] = move * exited
                auto_position_update_execution(
                    ts["entry_order_id"], status="exit_pending",
                    exited_quantity=exited,
                    protected_quantity=max(0, int(ts["quantity"]) - exited),
                    partial_exit_pnl=str(ts.get("pnl_base") or Decimal("0")),
                )
                continue
            if any(str(o.get("status", "")).lower() in _ACTIVE for o in related):
                if not ts.get("protection_confirmed"):
                    ts["protection_confirmed"] = True
                    auto_position_update_execution(ts["entry_order_id"], status="active")
                continue
            submitted = ts.get("protection_submitted_at")
            timed_out = submitted and (
                datetime.now(timezone.utc) - submitted
            ).total_seconds() >= max(15, self.monitor_interval * 2)
            terminal_failure = related and all(
                str(o.get("status", "")).lower() in {"canceled", "cancelled", "expired", "rejected", "error"}
                for o in related
            )
            if timed_out and not related and protection_id and hasattr(self._broker, "fetch_order"):
                try:
                    single = self._broker.fetch_order(protection_id)
                    candidate = single.get("order") if isinstance(single, dict) else None
                    if isinstance(candidate, dict) and candidate:
                        related = [candidate]
                        single_status = str(candidate.get("status", "")).lower()
                        if single_status == "filled":
                            self._finalize_confirmed_exit(symbol, ts, candidate)
                            continue
                        if single_status in _ACTIVE:
                            ts["protection_confirmed"] = True
                            auto_position_update_execution(ts["entry_order_id"], status="active")
                            continue
                        terminal_failure = single_status in {
                            "canceled", "cancelled", "expired", "rejected", "error"
                        }
                except Exception:
                    logger.exception("AutoTrader: single-order OCO verification failed for %s", symbol)

            if terminal_failure:
                self._execution_halted = True
                ts["broker_protected"] = False
                already_exited = int(ts.get("exit_exec_quantity") or 0)
                if already_exited:
                    ts["exited_base"] = already_exited
                    ts["pnl_base"] = ts.get("pnl_base", Decimal("0"))
                    ts["quantity"] = max(0, int(ts["quantity"]) - already_exited)
                auto_position_update_execution(
                    ts["entry_order_id"], status="attention",
                    last_error="broker OCO was not confirmed active",
                )
                if ts["quantity"] > 0:
                    self._exit_trailing_stop(
                        symbol, ts, ts["entry_price"], reason="protection_not_confirmed",
                    )
                elif already_exited:
                    synthetic = dict(partial or related[0])
                    synthetic["status"] = "filled"
                    synthetic["exec_quantity"] = 0
                    synthetic["avg_fill_price"] = str(ts["entry_price"])
                    self._finalize_confirmed_exit(symbol, ts, synthetic)
            elif timed_out:
                # Missing/slow acknowledgement is uncertain, not a rejection.
                # Fail closed and keep reconciling; a second sell would be unsafe.
                self._execution_halted = True
                auto_position_update_execution(
                    ts["entry_order_id"], status="attention",
                    last_error="broker OCO status is uncertain; no replacement exit submitted",
                )

        by_id = {str(o.get("id") or ""): o for o in orders}
        for exit_id, pending in list(self._pending_exits.items()):
            order = by_id.get(exit_id)
            status = str((order or {}).get("status", "")).lower()
            if status == "partially_filled":
                exited = int(float(order.get("exec_quantity") or 0))
                partial_pnl = Decimal(str(pending.get("pnl_base") or 0))
                partial_price = _safe_decimal(
                    order.get("avg_fill_price") or order.get("last_fill_price")
                )
                if exited and partial_price is not None:
                    move = (
                        partial_price - pending["entry_price"]
                        if pending["side"] == "buy"
                        else pending["entry_price"] - partial_price
                    )
                    partial_pnl += move * exited
                auto_position_update_execution(
                    pending["entry_order_id"], status="exit_pending",
                    exited_quantity=int(pending.get("exited_base") or 0) + exited,
                    protected_quantity=max(0, int(pending["quantity"]) - exited),
                    partial_exit_pnl=str(partial_pnl),
                )
                continue
            if not order or status != "filled":
                if order and status in {"canceled", "cancelled", "expired", "rejected", "error"}:
                    executed = int(float(order.get("exec_quantity") or 0))
                    remaining = max(0, int(pending["quantity"]) - executed)
                    if remaining <= 0:
                        ts = dict(pending)
                        ts["quantity"] = executed
                        ts["exited_base"] = int(pending.get("exited_base") or 0)
                        if self._finalize_confirmed_exit(pending["symbol"], ts, order):
                            self._pending_exits.pop(exit_id, None)
                        continue
                    self._pending_exits.pop(exit_id, None)
                    retries = int(pending.get("retries") or 0)
                    if retries >= 3:
                        self._execution_halted = True
                        auto_position_update_execution(
                            pending["entry_order_id"], status="attention",
                            exited_quantity=int(pending.get("exited_base") or 0) + executed,
                            last_error=f"exit failed after {retries} retries ({status})",
                        )
                        continue
                    try:
                        retry = self._broker.place_market_order(
                            symbol=pending["symbol"],
                            side="sell" if pending["side"] == "buy" else "buy_to_cover",
                            quantity=remaining,
                            tag=f"autopilot:{pending['entry_order_id']}:exit-retry-{retries + 1}",
                        )
                        retry_id = _extract_order_id(retry)
                        if not retry_id:
                            raise RuntimeError("retry returned no order id")
                        next_pending = dict(pending)
                        partial_pnl = Decimal(str(pending.get("pnl_base") or 0))
                        partial_price = _safe_decimal(
                            order.get("avg_fill_price") or order.get("last_fill_price")
                        )
                        if executed and partial_price is not None:
                            partial_move = (
                                partial_price - pending["entry_price"]
                                if pending["side"] == "buy"
                                else pending["entry_price"] - partial_price
                            )
                            partial_pnl += partial_move * executed
                        next_pending.update(
                            quantity=remaining, retries=retries + 1,
                            exited_base=int(pending.get("exited_base") or 0) + executed,
                            pnl_base=partial_pnl,
                        )
                        self._pending_exits[retry_id] = next_pending
                        auto_position_update_execution(
                            pending["entry_order_id"], status="exit_pending",
                            exit_order_id=retry_id,
                            exited_quantity=next_pending["exited_base"],
                            partial_exit_pnl=str(partial_pnl),
                        )
                    except Exception as exc:
                        self._execution_halted = True
                        auto_position_update_execution(
                            pending["entry_order_id"], status="attention",
                            last_error=f"exit retry submission failed: {exc}",
                        )
                continue
            ts = dict(pending)
            ts.setdefault("watermark", ts["entry_price"])
            ts.setdefault("stop_level", ts["entry_price"])
            if self._finalize_confirmed_exit(pending["symbol"], ts, order):
                self._pending_exits.pop(exit_id, None)

    # ── Exit submission bookkeeping ───────────────────────────────────────────

    @staticmethod
    def _next_exit_tag(ts: dict, reason: str) -> str:
        """Unique broker tag per exit attempt, so a lost acknowledgement can be
        found in the order list later without confusing it with a retry."""
        attempt = int(ts.get("exit_attempts") or 0) + 1
        ts["exit_attempts"] = attempt
        base = f"autopilot:{ts['entry_order_id']}:{reason}"
        return base if attempt == 1 else f"{base}-{attempt}"

    def _track_exit(self, symbol: str, ts: dict, exit_order_id: str, quantity: int, reason: str,
                    **db_fields) -> None:
        """Record a market exit the broker accepted; its fill closes the position."""
        ts.pop("exit_uncertain", None)
        ts["exit_submitted"] = True
        self._pending_exits[exit_order_id] = {
            "symbol": symbol, "side": ts["side"], "quantity": quantity,
            "entry_price": ts["entry_price"], "entry_order_id": ts["entry_order_id"],
            "reason": reason,
            "exited_base": int(ts.get("exited_base") or 0),
            "pnl_base": Decimal(str(ts.get("pnl_base") or 0)),
        }
        auto_position_update_execution(
            ts["entry_order_id"], status="exit_pending", exit_order_id=exit_order_id,
            **db_fields,
        )

    def _mark_exit_uncertain(self, ts: dict, exit_tag: str, reason: str, exc: Exception) -> None:
        """The exit request raised. It may still have reached the broker, so no
        code path may send another exit until _resolve_uncertain_exits has
        looked for this tag in the broker's order list."""
        self._execution_halted = True
        ts["exit_uncertain"] = True
        ts["exit_tag_attempt"] = exit_tag
        ts["exit_reason_attempt"] = reason
        ts["exit_attempted_at"] = datetime.now(timezone.utc)
        auto_position_update_execution(
            ts["entry_order_id"], status="attention",
            last_error=f"market exit submission failed ({type(exc).__name__}); "
                       f"attempt {ts.get('exit_attempts', 1)} of {MAX_EXIT_ATTEMPTS}",
        )

    def _resolve_uncertain_exits(self, orders: List[dict]) -> None:
        """Find each uncertain exit at the broker by its tag.

        Found and working/filled → track it like any accepted exit.
        Found but rejected with nothing executed, or absent after the grace
        period → the request never took effect, so retry (up to
        MAX_EXIT_ATTEMPTS). After that the position stays in 'attention' for
        a person to resolve.
        """
        now = datetime.now(timezone.utc)
        for symbol, ts in list(self._trailing_stops.items()):
            if not ts.get("exit_uncertain"):
                continue
            tag = ts.get("exit_tag_attempt")
            reason = ts.get("exit_reason_attempt") or "exit_retry"
            match = next((o for o in orders if tag and o.get("tag") == tag), None)
            if match is not None:
                status = str(match.get("status", "")).lower()
                executed = int(float(match.get("exec_quantity") or 0))
                if status in _ACTIVE or status == "filled" or executed > 0:
                    self._track_exit(symbol, ts, str(match.get("id")), int(ts["quantity"]), reason)
                    logger.warning("AutoTrader: exit for %s reached the broker despite an error (%s)",
                                   symbol, status)
                    continue
                if status not in _TERMINAL_NO_MORE_FILLS:
                    continue  # unknown state: keep waiting
            else:
                attempted = ts.get("exit_attempted_at") or now
                if (now - attempted).total_seconds() < UNCERTAIN_EXIT_GRACE_SECONDS:
                    continue
            if int(ts.get("exit_attempts") or 1) >= MAX_EXIT_ATTEMPTS:
                if not ts.get("exit_gave_up"):
                    ts["exit_gave_up"] = True
                    logger.error("AutoTrader: %s exit failed %d times — needs manual resolution",
                                 symbol, MAX_EXIT_ATTEMPTS)
                continue
            ts.pop("exit_uncertain", None)
            self._exit_trailing_stop(symbol, ts, ts.get("last") or ts["entry_price"], reason=reason)

    def _finalize_confirmed_exit(self, symbol: str, ts: dict, order: dict) -> bool:
        fill_price = _safe_decimal(order.get("avg_fill_price") or order.get("last_fill_price"))
        if fill_price is None:
            # Never close without a price: realized P&L would be wrong. Keep
            # the position tracked and flag it for a person.
            self._execution_halted = True
            logger.error("AutoTrader: exit %s for %s has no fill price", order.get("id"), symbol)
            auto_position_update_execution(
                ts["entry_order_id"], status="attention",
                last_error=f"exit {order.get('id')} reported without a fill price",
            )
            return False
        entry_price = ts["entry_price"]
        quantity = int(float(order.get("exec_quantity") or ts["quantity"]))
        total_exited = int(ts.get("exited_base") or 0) + quantity
        side = ts["side"]
        pnl = Decimal(str(ts.get("pnl_base") or 0)) + (
            ((fill_price - entry_price) if side == "buy" else (entry_price - fill_price)) * quantity
        )
        reason = ts.get("reason") or ("stop" if str(order.get("type", "")).startswith("stop") else "target")
        oid = ts["entry_order_id"]
        auto_position_update_execution(
            oid, status="closed", exited_quantity=total_exited, protected_quantity=0,
            close_reason=reason, exit_order_id=str(order.get("id") or ""),
        )
        if self._paper_mode and self._session_key:
            paper_trade_close(
                session_key=self._session_key, symbol=symbol, exit_price=str(fill_price),
                exit_type=reason, realized_pnl=str(round(pnl, 2)),
            )
        self._record_realized(pnl)
        if pnl < 0 and self._loss_cooldown_minutes > 0:
            self._loss_cooldowns[symbol] = datetime.now(timezone.utc) + timedelta(
                minutes=self._loss_cooldown_minutes
            )
        journal_add(
            event_type="auto_exit_filled", status="filled", symbol=symbol,
            quantity=total_exited, price=fill_price, order_id=str(order.get("id") or ""),
            payload={"entry_order_id": oid, "reason": reason, "realized_pnl": str(round(pnl, 2))},
        )
        self._trailing_stops.pop(symbol, None)
        return True

    # ── Trailing stop management ──────────────────────────────────────────────

    def _update_trailing_stops(self) -> None:
        """Fetch live quotes for all trailing-stop positions, update watermarks, exit if triggered."""
        if not self._trailing_stops:
            return

        for symbol in list(self._trailing_stops.keys()):
            ts = self._trailing_stops.get(symbol)
            if ts is None:
                continue
            try:
                quote = self._market.fetch_premarket_snapshot(symbol)
                # Use last trade price; fall back to mid if unavailable
                last = _safe_decimal(quote.get("last") or quote.get("close"))
                if last is None:
                    bid = _safe_decimal(quote.get("bid"))
                    ask = _safe_decimal(quote.get("ask"))
                    if bid and ask:
                        last = (bid + ask) / 2
                if last is None:
                    continue
                ts["last"] = last
                record_position_mark(symbol, ts, quote)
                # exit_uncertain: an earlier exit may be live at the broker;
                # _resolve_uncertain_exits decides whether another is safe.
                if ts.get("broker_protected") or ts.get("exit_submitted") or ts.get("exit_uncertain"):
                    continue

                side = ts["side"]
                trail = ts.get("trail", self._trail_amount)   # None → fixed stop
                target = ts.get("target")

                if side == "buy":
                    # Long: watermark is the highest price seen
                    if last > ts["watermark"]:
                        ts["watermark"] = last
                    if trail is not None:
                        ts["stop_level"] = max(ts["initial_stop"], ts["watermark"] - trail)
                    stopped = last <= ts["stop_level"]
                    hit_target = target is not None and last >= target
                else:
                    # Short: watermark is the lowest price seen
                    if last < ts["watermark"]:
                        ts["watermark"] = last
                    if trail is not None:
                        ts["stop_level"] = min(ts["initial_stop"], ts["watermark"] + trail)
                    stopped = last >= ts["stop_level"]
                    hit_target = target is not None and last <= target

                if stopped or hit_target:
                    reason = "target" if hit_target and not stopped else (
                        "trail_stop" if trail is not None else "stop")
                    logger.info(
                        "AUTO EXIT (%s) ▶ %s %s last=%s stop=%s target=%s watermark=%s",
                        reason, symbol, side.upper(), last, ts["stop_level"], target, ts["watermark"],
                    )
                    # A market exit fills at the bid (long) or ask (short), not
                    # at the last trade — use that for the recorded P&L.
                    book = _safe_decimal(quote.get("bid") if side == "buy" else quote.get("ask"))
                    self._exit_trailing_stop(symbol, ts, book or last, reason=reason)

            except Exception:
                logger.exception("AutoTrader: trailing stop update failed for %s", symbol)

    def _exit_trailing_stop(self, symbol: str, ts: dict, trigger_price: Decimal,
                            reason: str = "trail_stop") -> None:
        """Submit a market exit; broker confirmation performs the close/P&L transition."""
        side = ts["side"]
        quantity = ts["quantity"]
        exit_side = "sell" if side == "buy" else "buy_to_cover"
        entry_price = ts["entry_price"]
        exit_tag = self._next_exit_tag(ts, reason)

        try:
            resp = self._broker.place_market_order(
                symbol=symbol,
                side=exit_side,
                quantity=quantity,
                tag=exit_tag,
            )
            exit_order_id = _extract_order_id(resp)
            if not exit_order_id:
                raise RuntimeError("broker accepted exit without returning an order id")
        except Exception as exc:
            logger.exception("AutoTrader: trailing stop market exit failed for %s", symbol)
            journal_add(
                event_type="auto_trail_exit",
                status="failed",
                symbol=symbol,
                side=exit_side,
                quantity=quantity,
                reasons=[str(exc)],
            )
            self._mark_exit_uncertain(ts, exit_tag, reason, exc)
            return

        self._track_exit(symbol, ts, exit_order_id, quantity, reason)

        journal_add(
            event_type="auto_trail_exit",
            status="submitted",
            symbol=symbol,
            side=exit_side,
            quantity=quantity,
            order_id=exit_order_id,
            payload={
                "entry_price": str(entry_price),
                "watermark": str(ts["watermark"]),
                "stop_level": str(ts["stop_level"]),
                "target": str(ts["target"]) if ts.get("target") is not None else None,
                "exit_reason": reason,
                "trail_amount": str(ts["trail"]) if ts.get("trail") is not None else None,
                "trigger_price": str(trigger_price),
            },
        )
        logger.info(
            "AUTO EXIT SUBMITTED ▶ %s %s x%s entry=%s trigger=%s order=%s",
            side.upper(), symbol, quantity, entry_price, trigger_price, exit_order_id,
        )

    # ── daily_picks strategy ──────────────────────────────────────────────────

    def _picks_cycle(self) -> None:
        """Build the Daily Picks snapshot, act on detected setups, record the round."""
        started = _time.monotonic()
        snap = None
        try:
            snap = self._picks_cycle_decide()
        finally:
            if snap is not None:
                try:
                    regime = self._regime.get_regime().to_dict()
                except Exception:
                    regime = None
                record_scan_round(
                    strategy=self._strategy, paper_mode=self._paper_mode, snapshot=snap,
                    decisions=(self._last_picks or {}).get("decisions") or [], regime=regime,
                    duration_ms=int((_time.monotonic() - started) * 1000))

    def _picks_cycle_decide(self) -> Optional[dict]:
        """Returns the snapshot it acted on, or None when past the last entry time."""
        now_et = datetime.now(_ET)
        if now_et.time() >= self._last_entry_time:
            logger.debug("AutoTrader: past last entry time %s — no new entries", self._last_entry_time)
            return None
        snap = self._picks_snapshot()
        setups = snap.get("setups") or []
        self._last_picks = {
            "snapshot_at": snap.get("snapshot_at"),
            "phase": snap.get("phase"),
            "universe": (snap.get("universe") or {}).get("source"),
            "setups": [p["symbol"] for p in setups],
            "watchlist": [p["symbol"] for p in snap.get("watchlist") or []],
            "warnings": snap.get("warnings") or [],
            "decisions": [],
        }
        if snap.get("phase") != "open":
            return snap
        for pick in setups:
            try:
                decision, reasons, extra = self._decide_pick(pick)
            except Exception as exc:
                logger.exception("AutoTrader: picks decision failed for %s", pick.get("symbol"))
                decision, reasons, extra = "failed", [type(exc).__name__], {}
            setup = pick.get("setup") or {}
            plan = pick.get("plan") or {}
            self._last_picks["decisions"].append(
                {"symbol": pick["symbol"], "decision": decision, "reasons": reasons})
            key = (pick["symbol"], setup.get("setup"), setup.get("trigger"), now_et.date())
            if key in self._seen_setups and decision != "entered":
                continue  # already journaled this setup today
            self._seen_setups.add(key)
            journal_add(
                event_type="pick_candidate",
                status=decision,
                symbol=pick["symbol"],
                side="buy" if plan.get("direction") == "long" else "sell_short",
                quantity=plan.get("quantity"),
                price=plan.get("entry_price"),
                order_id=extra.get("order_id"),
                reasons=reasons,
                payload={
                    "snapshot_at": snap.get("snapshot_at"),
                    "paper_mode": self._paper_mode,
                    "universe": (snap.get("universe") or {}).get("source"),
                    "rvol": pick.get("rvol"),
                    "atr": pick.get("atr"),
                    "setup": setup,
                    "plan": {k: plan.get(k) for k in ("direction", "entry_price", "max_entry", "stop_price",
                                                      "target_price", "stop_loss", "target_gain", "quantity")},
                    "quote": extra.get("quote"),
                },
            )
        return snap

    def _pick_safeguards(self, pick: dict, long: bool) -> Optional[str]:
        """Checks that don't need a quote. Returns the skip reason, or None.

        - Shorts are off unless AUTOPILOT_PICKS_ALLOW_SHORTS=true: borrow
          availability isn't checked and paper mode doesn't model it.
        - Even when on, a stock already down ≥ PICKS_SSR_DROP_PCT from the prior
          close is likely under the short-sale restriction (Rule 201).
        - Market stand-down: same VIX gate as the scalp strategy.
        - At most AUTOPILOT_PICKS_MAX_PER_SECTOR open/pending positions per
          sector (0 = no limit), so one theme can't fill every slot.
        """
        if not long:
            if os.environ.get("AUTOPILOT_PICKS_ALLOW_SHORTS", "").strip().lower() != "true":
                return "short setups are off (set AUTOPILOT_PICKS_ALLOW_SHORTS=true to allow)"
            gap = float(pick.get("gap_pct") or 0)
            if gap <= -PICKS_SSR_DROP_PCT:
                return f"down {gap:.1f}% from the prior close: short-sale restriction likely"

        try:
            regime = self._regime.get_regime()
            if regime.stand_down:
                return f"market stand-down (VIX {regime.vix or 0:.1f})"
        except Exception:
            # Soft gate: a VIX outage shouldn't stop trading; the risk limits still apply
            logger.warning("AutoTrader: market regime unavailable for the picks gate")

        try:
            max_sector = int(os.environ.get("AUTOPILOT_PICKS_MAX_PER_SECTOR", PICKS_MAX_PER_SECTOR))
        except ValueError:
            max_sector = PICKS_MAX_PER_SECTOR
        if max_sector > 0:
            sector = _fetch_symbol_meta(pick["symbol"]).get("sector")
            if sector:
                held = set(self._trailing_stops) | {e["symbol"] for e in self._pending_entries.values()}
                same = sorted(s for s in held if _fetch_symbol_meta(s).get("sector") == sector)
                if len(same) >= max_sector:
                    return f"already {len(same)} position(s) in {sector} ({', '.join(same)})"
        return None

    def _decide_pick(self, pick: dict):
        """Re-check a detected setup against a fresh quote; place the entry if it
        still holds. Returns (decision, reasons, extra)."""
        symbol = pick["symbol"]
        plan = pick.get("plan") or {}
        if plan.get("setup_state") != "setup_detected" or plan.get("max_entry") is None:
            return "skipped", ["no detected setup"], {}
        if symbol in self._trailing_stops:
            return "skipped", ["already holding a position"], {}
        if symbol in {v["symbol"] for v in self._pending_entries.values()}:
            return "skipped", ["entry already pending"], {}
        cooldown_until = self._loss_cooldowns.get(symbol)
        if cooldown_until and cooldown_until > datetime.now(timezone.utc):
            return "skipped", ["loss cooldown"], {}

        long = plan["direction"] == "long"
        side = "buy" if long else "sell_short"
        sgn = 1 if long else -1
        guard = self._pick_safeguards(pick, long)
        if guard:
            return "skipped", [guard], {}
        quote = self._market.fetch_premarket_snapshot(symbol)
        bid, ask = _safe_decimal(quote.get("bid")), _safe_decimal(quote.get("ask"))
        q = {"bid": str(bid) if bid else None, "ask": str(ask) if ask else None}
        px = ask if long else bid
        if not bid or not ask or not px:
            return "skipped", ["no live bid/ask"], {"quote": q}
        if px < min_entry_price():
            return "skipped", [f"price {px} below the ${min_entry_price()} minimum (no penny stocks)"], {"quote": q}
        max_entry = Decimal(str(plan["max_entry"]))
        stop_price = Decimal(str(plan["stop_price"]))
        if sgn * (px - max_entry) > 0:
            return "skipped", [f"price {px} ran past the no-chase limit {max_entry}"], {"quote": q}
        if sgn * (px - stop_price) <= 0:
            return "skipped", [f"price {px} is already through the plan stop {stop_price}"], {"quote": q}
        atr = Decimal(str(pick.get("atr") or 0))
        spread = ask - bid
        if spread > max(Decimal("0.011"), Decimal("0.025") * atr):
            return "skipped", [f"spread {spread} too wide for ATR {atr}"], {"quote": q}

        max_loss = Decimal(str(abs(load_risk_config().max_daily_loss)))
        day_pnl = self._day_pnl()
        if day_pnl <= -max_loss:
            return "skipped", [f"AutoPilot day P&L {day_pnl:.2f} breached max loss -{max_loss:.2f}"], {"quote": q}

        # The plan sizes for a fixed $ risk; a tight stop on a cheap stock can ask
        # for more shares than allowed. Cap it (risking less) rather than skip.
        quantity = min(int(plan["quantity"]), load_risk_config().max_position_size)
        if quantity < 1:
            return "skipped", ["plan quantity below 1 share"], {"quote": q}
        try:
            orders_resp = self._broker.fetch_orders()
            balances = self._broker.fetch_balances()
            positions_resp = self._broker.fetch_positions()
        except Exception as exc:
            return "skipped", [f"broker state unavailable ({type(exc).__name__})"], {"quote": q}
        risk = validate_order(
            symbol=symbol, side=side, quantity=quantity, price=px,
            quote={"bid": float(bid), "ask": float(ask), "volume": pick.get("avg_volume") or 0},
            orders_response=orders_resp,
            portfolio_payload=minimal_portfolio(balances, positions_resp),
            held_symbols=set(self._trailing_stops),
        )
        if not risk["allowed"]:
            return "skipped", risk["reasons"], {"quote": q}

        exit_plan = {"stop_d": Decimal(str(plan["stop_loss"])), "target_d": Decimal(str(plan["target_gain"]))}
        order_id = self._place_entry(symbol, side, px, px - sgn * exit_plan["stop_d"],
                                     quantity=quantity, exit_plan=exit_plan)
        if not order_id:
            return "failed", ["order placement failed"], {"quote": q}
        return "entered", [plan.get("entry_type") or "entry"], {"quote": q, "order_id": order_id}

    # ── Entry timeout ─────────────────────────────────────────────────────────

    def _expire_stale_entries(self) -> None:
        now = datetime.now(timezone.utc)
        for order_id, entry in list(self._pending_entries.items()):
            if entry.get("cancel_requested"):
                continue
            age = (now - entry["placed_at"]).total_seconds()
            if age < self._entry_timeout_seconds:
                continue
            symbol = entry["symbol"]
            logger.info(
                "AutoTrader: entry %s for %s timed out after %ds — cancelling",
                order_id, symbol, int(age),
            )
            try:
                self._broker.cancel_order(order_id)
                entry["cancel_requested"] = True
                auto_position_update_execution(order_id, status="cancel_pending")
            except Exception as exc:
                logger.exception("AutoTrader: cancel timed-out entry %s failed", order_id)
                self._execution_halted = True
                auto_position_update_execution(
                    order_id, status="attention", last_error=f"entry cancellation failed: {exc}",
                )
                continue
            journal_add(
                event_type="auto_entry_timeout",
                status="cancel_pending",
                symbol=symbol,
                order_id=order_id,
                payload={"age_seconds": int(age), "timeout": self._entry_timeout_seconds},
            )
            # Keep tracking until fetch_orders confirms canceled/expired/rejected
            # or reveals a fill that now requires protection.

    # ── EOD flat ──────────────────────────────────────────────────────────────

    async def _eod_check(self) -> None:
        now = datetime.now(_ET)
        if self._eod_flattened_on == now.date():
            return
        if now.time() >= self._session_end:
            logger.info(
                "AutoTrader: session end %s ET reached — flattening all positions",
                self._session_end,
            )
            complete = await asyncio.to_thread(self._flatten_all_sync, "eod_flat")
            if complete:
                self._eod_flattened_on = now.date()

    def _flatten_all_sync(self, reason: str) -> bool:
        # Once flatten starts, no scan already in progress may place a late entry.
        with self._execution_lock:
            self._accepting_entries = False
            return self._flatten_all_locked(reason)

    def _flatten_all_locked(self, reason: str) -> bool:
        """Cancel AutoPilot's pending entries and market-close the positions AutoPilot opened.

        Only positions AutoPilot itself opened are closed. Other holdings in the
        brokerage account (long-term stocks, options) are never touched.
        """
        self._flattening = True

        # 1. Cancel entries first. Existing OCOs stay live while a stale entry
        # cancellation is unresolved, so held positions never lose protection.
        for order_id, entry in list(self._pending_entries.items()):
            if entry.get("cancel_requested"):
                continue
            try:
                self._broker.cancel_order(order_id)
                entry["cancel_requested"] = True
                auto_position_update_execution(order_id, status="cancel_pending")
                journal_add(
                    event_type="auto_flat_cancel",
                    status="cancel_pending",
                    symbol=entry["symbol"],
                    order_id=order_id,
                    payload={"reason": reason},
                )
            except Exception:
                logger.exception("AutoTrader: failed to cancel entry %s during flatten", order_id)
                self._execution_halted = True
        # Resolve any cancel/fill races. Unresolved entries keep EOD incomplete,
        # but do not prevent already-held positions from being flattened.
        self._check_fills_and_place_exits()
        if self._pending_entries:
            logger.warning("AutoTrader flatten: %d entry cancellation(s) still unresolved", len(self._pending_entries))

        self._reconcile_exits()
        owned = self._owned_positions()

        # 2. Cancel each broker OCO and confirm its terminal state before sending
        # a replacement market exit. A filled OCO wins the race and is reconciled;
        # an active/unknown OCO leaves that symbol protected and deferred.
        safe_to_flatten = set(owned)
        try:
            before = _normalize_orders(self._broker.fetch_orders())
            for symbol, ts in list(self._trailing_stops.items()):
                if symbol not in owned or ts.get("exit_submitted") or ts.get("exit_uncertain"):
                    safe_to_flatten.discard(symbol)
                    continue
                tag = ts.get("exit_tag")
                protection_id = str(ts.get("protection_order_id") or "")
                if not tag:
                    continue  # unprotected position: emergency flatten is appropriate
                related = [
                    o for o in before
                    if o.get("tag") == tag
                    or str(o.get("parent_id") or "") == protection_id
                    or str(o.get("id") or "") == protection_id
                ]
                if any(str(o.get("status", "")).lower() == "filled" for o in related):
                    self._reconcile_exits()
                    safe_to_flatten.discard(symbol)
                    continue
                for order in related:
                    if str(order.get("status", "")).lower() in _ACTIVE:
                        self._broker.cancel_order(str(order.get("id")))

            after = _normalize_orders(self._broker.fetch_orders())
            for symbol, ts in list(self._trailing_stops.items()):
                if symbol not in safe_to_flatten or not ts.get("exit_tag"):
                    continue
                tag = ts["exit_tag"]
                protection_id = str(ts.get("protection_order_id") or "")
                related = [
                    o for o in after
                    if o.get("tag") == tag
                    or str(o.get("parent_id") or "") == protection_id
                    or str(o.get("id") or "") == protection_id
                ]
                statuses = {str(o.get("status", "")).lower() for o in related}
                if "filled" in statuses:
                    self._reconcile_exits()
                    safe_to_flatten.discard(symbol)
                elif statuses & _ACTIVE or not related:
                    safe_to_flatten.discard(symbol)
                    logger.warning("AutoTrader flatten deferred for %s: OCO cancellation unconfirmed", symbol)
                else:
                    ts["oco_cancel_expected"] = True
                    ts["broker_protected"] = False
        except Exception:
            self._execution_halted = True
            logger.exception("AutoTrader flatten: could not confirm protection cancellation")
            safe_to_flatten.clear()

        # 3. Market-close AutoPilot's positions, capped at what the broker
        #    actually holds in the same direction
        try:
            held = {
                str(p.get("symbol", "")).upper(): int(float(p.get("quantity") or 0))
                for p in _normalize_positions(self._broker.fetch_positions())
            }
        except Exception:
            logger.exception("AutoTrader: could not fetch positions for flatten")
            held = {}

        closed = 0
        exit_prices: Dict[str, Decimal] = {}
        for symbol, (side, own_qty) in owned.items():
            if symbol not in safe_to_flatten:
                continue
            if any(p.get("symbol") == symbol for p in self._pending_exits.values()):
                continue
            broker_qty = held.get(symbol, 0)
            if side == "buy":
                qty = min(own_qty, max(broker_qty, 0))
                exit_side = "sell"
            else:
                qty = min(own_qty, max(-broker_qty, 0))
                exit_side = "buy_to_cover"
            if qty <= 0:
                logger.warning(
                    "AutoTrader flatten: %s %s x%s not held at broker (holding %s) — skipping",
                    side, symbol, own_qty, broker_qty,
                )
                continue
            try:
                quote = self._market.fetch_premarket_snapshot(symbol)
                px = _safe_decimal(quote.get("bid") if side == "buy" else quote.get("ask")) \
                    or _safe_decimal(quote.get("last"))
                if px:
                    exit_prices[symbol] = px
            except Exception:
                logger.debug("AutoTrader flatten: no quote for %s", symbol)
            try:
                ts = self._trailing_stops.get(symbol)
                if ts is None:
                    rows = []
                    for state in ("active", "protection_pending", "exit_pending", "attention"):
                        rows.extend(auto_position_list(status=state))
                    pos = next(
                        (p for p in rows if str(p.get("symbol", "")).upper() == symbol),
                        None,
                    )
                    if not pos or not pos.get("entry_order_id") or not pos.get("fill_price"):
                        self._execution_halted = True
                        logger.error("AutoTrader flatten: no durable execution state for %s", symbol)
                        continue
                    entry_px = _safe_decimal(pos["fill_price"])
                    stop_px = _safe_decimal(pos.get("stop_price")) or entry_px
                    ts = {
                        "entry_price": entry_px, "watermark": entry_px,
                        "stop_level": stop_px, "initial_stop": stop_px,
                        "entry_order_id": pos["entry_order_id"],
                        "side": side, "quantity": qty, "trail": None, "target": None,
                        "broker_protected": False,
                    }
                    self._trailing_stops[symbol] = ts
                flat_tag = self._next_exit_tag(ts, "flat")
                try:
                    resp = self._broker.place_market_order(
                        symbol=symbol,
                        side=exit_side,
                        quantity=qty,
                        tag=flat_tag,
                    )
                    exit_order_id = _extract_order_id(resp)
                    if not exit_order_id:
                        raise RuntimeError("flatten order returned no order id")
                except Exception as exc:
                    # Same rule as any exit: it may have reached the broker, so
                    # nothing resends until the tag lookup says it is safe.
                    self._mark_exit_uncertain(ts, flat_tag, "flat", exc)
                    raise
                self._track_exit(symbol, ts, exit_order_id, qty, reason,
                                 close_reason=reason, protected_quantity=0)
                closed += 1
                journal_add(
                    event_type="auto_flat_market",
                    status="accepted",
                    symbol=symbol,
                    side=exit_side,
                    quantity=abs(qty),
                    payload={"reason": reason},
                    response=resp,
                )
                logger.info(
                    "AUTO FLAT ■ %s %s x%s (%s)",
                    exit_side.upper(), symbol, abs(qty), reason,
                )
            except Exception as exc:
                logger.exception("AutoTrader: market flatten failed for %s", symbol)
                journal_add(
                    event_type="auto_flat_market",
                    status="failed",
                    symbol=symbol,
                    side=exit_side,
                    quantity=abs(qty),
                    reasons=[str(exc)],
                    payload={"reason": reason},
                )

        if self._paper_mode and hasattr(self._broker, "tick"):
            try:
                self._broker.tick(self._market)
            except Exception:
                logger.exception("AutoTrader: paper flatten fill simulation failed")
        self._reconcile_exits()

        if self._paper_mode and self._session_key:
            # Trades not already closed by a simulated fill get the quoted exit price
            paper_trade_close_all_open(
                self._session_key,
                exit_type=reason,
                exit_prices={k: str(v) for k, v in exit_prices.items()},
            )
            if reason in ("eod_flat",):
                paper_session_close(self._session_key)

        journal_add(
            event_type="auto_session_flat",
            status="completed",
            payload={"reason": reason, "positions_closed": closed},
        )
        unresolved = bool(self._pending_entries or self._pending_exits or self._trailing_stops)
        logger.info("AutoTrader: flatten submitted — %d positions (%s), unresolved=%s", closed, reason, unresolved)
        return not unresolved

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _is_within_session(self) -> bool:
        now_et = datetime.now(_ET).time()
        return self._session_start <= now_et < self._session_end

    def _is_lunch_chop(self) -> bool:
        """11:30–13:30 ET: low follow-through, high whipsaw — no new entries."""
        now_et = datetime.now(_ET).time()
        return time(11, 30) <= now_et < time(13, 30)

    def _db_paper_stats(self) -> dict:
        """Compute paper trading stats from DB paper_trade records — always accurate."""
        from api.database import paper_session_trades
        try:
            trades = paper_session_trades(self._session_key)
        except Exception:
            return {"realized_pnl": 0.0, "wins": 0, "losses": 0, "win_rate": None, "open_positions": 0}

        wins = losses = open_count = 0
        realized_pnl = 0.0
        for t in trades:
            pnl = t.get("realized_pnl")
            if pnl is not None:
                pnl_f = float(pnl)
                realized_pnl += pnl_f
                if pnl_f > 0:
                    wins += 1
                else:
                    losses += 1
            else:
                open_count += 1

        closed = wins + losses
        win_rate = round(wins / closed * 100, 1) if closed else None
        # Cash estimate: starting cash adjusted for open positions cost basis
        try:
            cash = float(self._broker._cash) if hasattr(self._broker, "_cash") else None
        except Exception:
            cash = None
        return {
            "realized_pnl": round(realized_pnl, 2),
            "cash": cash,
            "open_positions": open_count,
            "wins": wins,
            "losses": losses,
            "win_rate": win_rate,
        }

    def _is_tradeable(self, outcome: TickerOutcome) -> bool:
        if not outcome.gate_pass:
            return False
        scalp = outcome.scalp
        if scalp is None or scalp.action != "scalp_candidate":
            return False
        if scalp.score < self._min_scalp_score:
            return False
        if outcome.bias not in (Bias.LONG, Bias.SHORT):
            return False
        # Skip if we already have a PENDING (unfilled) entry for this symbol — avoid double entries.
        # Re-entry after a completed trade is allowed (supports same-symbol scalping style).
        tracked = {v["symbol"] for v in self._pending_entries.values()}
        pending_db = {p["symbol"] for p in auto_position_list(status="pending_fill")}
        if outcome.ticker in tracked | pending_db:
            return False
        # Also skip if an active trailing-stop position is still open for this symbol
        if outcome.ticker in self._trailing_stops:
            return False

        # Skip if symbol is in loss cooldown (stop-out protection)
        cooldown_until = self._loss_cooldowns.get(outcome.ticker)
        if cooldown_until and cooldown_until > datetime.now(timezone.utc):
            remaining = int((cooldown_until - datetime.now(timezone.utc)).total_seconds() / 60)
            logger.info(
                "AutoTrader: %s in loss cooldown — %d min remaining, skipping",
                outcome.ticker, remaining,
            )
            journal_add(
                event_type="auto_cooldown",
                status="skipped",
                symbol=outcome.ticker,
                reasons=[f"Loss cooldown: {remaining} min remaining"],
                payload={"expires_at": cooldown_until.isoformat()},
            )
            return False

        # ── Quality filters (earnings, short interest, sector) ────────────────
        meta = _fetch_symbol_meta(outcome.ticker)

        if meta["earnings_blackout"]:
            logger.info("AutoTrader: %s has earnings within 3 days — skipping", outcome.ticker)
            journal_add(
                event_type="auto_entry_rejected",
                status="rejected",
                symbol=outcome.ticker,
                reasons=["Earnings within 3 days"],
            )
            return False

        si = meta["short_pct"]
        if si is not None and si > 0.15:
            logger.info(
                "AutoTrader: %s short interest %.1f%% > 15%% — meme/squeeze risk, skipping",
                outcome.ticker, si * 100,
            )
            journal_add(
                event_type="auto_entry_rejected",
                status="rejected",
                symbol=outcome.ticker,
                reasons=[f"Short interest {si*100:.1f}% exceeds 15% threshold"],
            )
            return False

        sector = meta["sector"]
        if sector is not None and sector not in _ALLOWED_SECTORS:
            logger.info(
                "AutoTrader: %s sector '%s' not in allowed list — skipping",
                outcome.ticker, sector,
            )
            journal_add(
                event_type="auto_entry_rejected",
                status="rejected",
                symbol=outcome.ticker,
                reasons=[f"Sector '{sector}' not in approved trading sectors"],
            )
            return False

        return True

    def _restore_active_positions(self) -> None:
        """On start-up, put still-held positions from a previous run back under a trailing stop.

        A DB 'active' position whose shares are still held at the broker gets its
        trailing stop rebuilt from the recorded fill and initial stop. Positions
        the broker no longer holds are marked closed.
        """
        active = (
            auto_position_list(status="active")
            + auto_position_list(status="protection_pending")
        )
        if not active:
            return
        try:
            held = {
                str(p.get("symbol", "")).upper(): int(float(p.get("quantity") or 0))
                for p in _normalize_positions(self._broker.fetch_positions())
            }
        except Exception:
            logger.exception("AutoTrader: could not fetch positions to restore trailing stops")
            held = None
            self._execution_halted = True

        restored = closed = 0
        for pos in active:
            oid = pos.get("entry_order_id")
            symbol = str(pos.get("symbol", "")).upper()
            side = pos.get("side")
            qty = int(pos.get("quantity") or 0)
            fill = _safe_decimal(pos.get("fill_price"))
            stop = _safe_decimal(pos.get("stop_price"))
            broker_qty = (held or {}).get(symbol, 0)
            still_held = broker_qty > 0 if side == "buy" else broker_qty < 0
            if held is not None and still_held and fill and stop and symbol not in self._trailing_stops:
                fixed = pos.get("strategy") == "daily_picks"
                exit_tag = pos.get("exit_tag")
                restore_qty = min(int(pos.get("filled_quantity") or qty), abs(broker_qty))
                target = _safe_decimal(pos.get("profit_target")) if fixed else (
                    fill + (self._profit_target if side == "buy" else -self._profit_target)
                )
                if not exit_tag:
                    # Upgrade legacy active rows to broker-side protection before
                    # accepting any new entries after restart.
                    exit_tag = f"autopilot:{oid}:exit"
                    try:
                        protection = self._broker.place_oco_exit(
                            symbol=symbol,
                            side="sell" if side == "buy" else "buy_to_cover",
                            quantity=restore_qty,
                            profit_price=target,
                            stop_price=stop,
                            duration="day",
                            tag=exit_tag,
                        )
                        protection_id = _extract_order_id(protection)
                        if not protection_id:
                            raise RuntimeError("restart OCO returned no order id")
                        auto_position_set_fill(
                            oid, fill_price=str(fill), exit_order_id=protection_id,
                            filled_quantity=restore_qty, protected_quantity=restore_qty,
                            exit_tag=exit_tag,
                        )
                    except Exception as exc:
                        self._execution_halted = True
                        auto_position_update_execution(
                            oid, status="attention", last_error=f"restart protection failed: {exc}",
                        )
                        logger.exception("AutoTrader: could not protect restored position %s", symbol)
                        self._trailing_stops[symbol] = {
                            "entry_price": fill, "watermark": fill,
                            "stop_level": stop, "initial_stop": stop,
                            "side": side, "quantity": restore_qty,
                            "entry_order_id": oid, "trail": None, "target": target,
                            "broker_protected": False,
                        }
                        self._exit_trailing_stop(symbol, self._trailing_stops[symbol], fill,
                                                 reason="restart_protection_failed")
                        continue
                else:
                    protection_id = pos.get("exit_order_id")
                self._trailing_stops[symbol] = {
                    "entry_price": fill,
                    "watermark": fill,
                    "stop_level": stop,
                    "initial_stop": stop,
                    "side": side,
                    "quantity": restore_qty,
                    "entry_order_id": oid,
                    # daily_picks rows store the absolute planned target in profit_target
                    "trail": None,
                    "target": target,
                    "broker_protected": True,
                    "exit_tag": exit_tag,
                    "protection_order_id": protection_id,
                    "protection_submitted_at": datetime.now(timezone.utc),
                    "protection_confirmed": pos.get("status") == "active",
                }
                restored += 1
            elif held is not None and oid:
                auto_position_close(oid, reason="not_held_at_start")
                closed += 1
            # held is None → broker unreachable: leave the DB row active so the
            # next start can try again rather than forgetting the position

        logger.info(
            "AutoTrader: start-up — restored %d trailing stop(s), closed %d stale position(s)",
            restored, closed,
        )
        journal_add(
            event_type="auto_session",
            status="restore",
            payload={"restored": restored, "stale_closed": closed},
        )

    def _owned_positions(self) -> Dict[str, tuple]:
        """symbol → (side, quantity) for every position AutoPilot opened and still tracks."""
        owned: Dict[str, tuple] = {
            sym: (ts["side"], int(ts["quantity"])) for sym, ts in self._trailing_stops.items()
        }
        for status in ("active", "protection_pending", "exit_pending", "attention"):
            for pos in auto_position_list(status=status):
                sym = str(pos.get("symbol", "")).upper()
                remaining = max(
                    0,
                    int(pos.get("filled_quantity") or pos.get("quantity") or 0)
                    - int(pos.get("exited_quantity") or 0),
                )
                if sym and sym not in owned and remaining:
                    owned[sym] = (pos.get("side"), remaining)
        return owned

    def _restore_pending_exits(self) -> None:
        """Resume broker-confirmation tracking for exits submitted before restart."""
        rows = auto_position_list(status="exit_pending")
        if not rows:
            return
        try:
            orders = {
                str(o.get("id") or ""): o for o in _normalize_orders(self._broker.fetch_orders())
            }
        except Exception as exc:
            self._execution_halted = True
            logger.exception("AutoTrader: cannot reconcile pending exits at startup")
            for pos in rows:
                auto_position_update_execution(
                    pos["entry_order_id"], status="attention",
                    last_error=f"startup exit reconciliation failed: {exc}",
                )
            return

        for pos in rows:
            exit_id = str(pos.get("exit_order_id") or "")
            order = orders.get(exit_id)
            filled_qty = int(pos.get("filled_quantity") or pos.get("quantity") or 0)
            exited_qty = int(pos.get("exited_quantity") or 0)
            current_exec = int(float((order or {}).get("exec_quantity") or 0))
            saved_pnl = _safe_decimal(pos.get("partial_exit_pnl")) or Decimal("0")
            if current_exec >= exited_qty:
                # The current order's cumulative fill contains every exit the DB
                # had observed; its average price supersedes that partial snapshot.
                prior_exited = 0
                saved_pnl = Decimal("0")
            else:
                prior_exited = exited_qty - current_exec
                current_price = _safe_decimal(
                    (order or {}).get("avg_fill_price") or (order or {}).get("last_fill_price")
                )
                if current_exec and current_price is not None:
                    entry_px = _safe_decimal(pos.get("fill_price")) or Decimal("0")
                    current_move = (
                        current_price - entry_px if pos["side"] == "buy" else entry_px - current_price
                    )
                    saved_pnl -= current_move * current_exec
            state = {
                "symbol": pos["symbol"], "side": pos["side"],
                "quantity": max(0, filled_qty - prior_exited),
                "exited_base": prior_exited,
                "pnl_base": saved_pnl,
                "entry_price": _safe_decimal(pos.get("fill_price")) or Decimal("0"),
                "entry_order_id": pos["entry_order_id"],
                "reason": pos.get("close_reason") or "recovered_exit",
            }
            status = str((order or {}).get("status", "")).lower()
            if status == "filled":
                state.update(watermark=state["entry_price"], stop_level=state["entry_price"])
                self._finalize_confirmed_exit(pos["symbol"], state, order)
            elif status in _ACTIVE:
                self._pending_exits[exit_id] = state
            else:
                self._execution_halted = True
                auto_position_update_execution(
                    pos["entry_order_id"], status="attention",
                    last_error=f"exit {exit_id or '<missing>'} is not working or filled ({status or 'missing'})",
                )

    def _restore_attention_positions(self) -> None:
        """Keep 'attention' positions visible after a restart, but hands-off.

        Their last exit attempt's outcome is unknown, so sending another order
        could double the exit. They are tracked (status, P&L, halt) with no
        automatic exit until a person resolves them via resolve_attention().
        """
        for pos in auto_position_list(status="attention"):
            symbol = str(pos.get("symbol", "")).upper()
            oid = pos.get("entry_order_id")
            fill = _safe_decimal(pos.get("fill_price"))
            if not symbol or not oid or symbol in self._trailing_stops:
                continue
            self._execution_halted = True
            if fill is None:
                continue  # never filled: nothing held, but still needs review
            qty = max(0, int(pos.get("filled_quantity") or pos.get("quantity") or 0)
                      - int(pos.get("exited_quantity") or 0))
            stop = _safe_decimal(pos.get("stop_price")) or fill
            self._trailing_stops[symbol] = {
                "entry_price": fill, "watermark": fill, "stop_level": stop, "initial_stop": stop,
                "side": pos.get("side"), "quantity": qty, "entry_order_id": oid,
                "trail": None, "target": None, "broker_protected": False,
                "exit_uncertain": True, "exit_gave_up": True, "exit_attempts": MAX_EXIT_ATTEMPTS,
                "needs_manual": True,
            }
            logger.error("AutoTrader: %s restored in 'attention' — no automatic exits until resolved", symbol)

    def resolve_attention(self, entry_order_id: str, note: str = "") -> dict:
        """A person confirms an 'attention' position is handled at the broker.

        The caller closes the DB row first (see POST /auto/positions/{id}/resolve).
        This drops AutoPilot's in-memory state for it and lets the execution
        halt clear if nothing else is unresolved. It never sends an order:
        whatever is still held at the broker stays as-is.
        """
        with self._execution_lock:
            symbol = None
            for sym, ts in list(self._trailing_stops.items()):
                if ts.get("entry_order_id") == entry_order_id:
                    symbol = sym
                    self._trailing_stops.pop(sym, None)
            for exit_id, pending in list(self._pending_exits.items()):
                if pending.get("entry_order_id") == entry_order_id:
                    symbol = symbol or pending.get("symbol")
                    self._pending_exits.pop(exit_id, None)
            self._pending_entries.pop(entry_order_id, None)
            self._maybe_clear_execution_halt()
            return {"symbol": symbol, "execution_halted": self._execution_halted}

    def _seed_realized_today(self) -> None:
        """Load today's realized trailing-stop P&L from the journal so a restart
        mid-day doesn't reset the daily loss limit."""
        today = datetime.now(_ET).date()
        start_utc = datetime.combine(today, time(0, 0), tzinfo=_ET).astimezone(timezone.utc).replace(tzinfo=None)
        total = Decimal("0")
        try:
            for ev in journal_events_since("auto_exit_filled", "filled", start_utc):
                pnl = _safe_decimal((ev.get("payload") or {}).get("realized_pnl"))
                if pnl is not None:
                    total += pnl
        except Exception:
            logger.exception("AutoTrader: could not load today's realized P&L")
        self._realized_by_day[today] = total

    def _record_realized(self, pnl) -> None:
        today = datetime.now(_ET).date()
        self._realized_by_day[today] = self._realized_by_day.get(today, Decimal("0")) + Decimal(str(pnl))

    def _day_pnl(self) -> Decimal:
        """Realized P&L of today's AutoPilot exits plus unrealized P&L of open positions."""
        total = self._realized_by_day.get(datetime.now(_ET).date(), Decimal("0"))
        for ts in self._trailing_stops.values():
            last = ts.get("last")
            if last is None:
                continue
            move = (last - ts["entry_price"]) if ts["side"] == "buy" else (ts["entry_price"] - last)
            total += move * ts["quantity"]
        return total

    def _reconcile_pending(self) -> None:
        """On start-up, reload any pending_fill positions from DB into memory."""
        for pos in auto_position_list(status="pending_fill") + auto_position_list(status="cancel_pending"):
            oid = pos.get("entry_order_id")
            if not oid or oid in self._pending_entries:
                continue
            initial_stop = _safe_decimal(pos.get("stop_price") or "0") or Decimal("0")
            self._pending_entries[oid] = {
                "symbol": pos["symbol"],
                "side": pos["side"],
                "quantity": pos["quantity"],
                "entry_price": _safe_decimal(pos.get("fill_price") or "0") or Decimal("0"),
                "initial_stop": initial_stop,
                "planned_stop": initial_stop,
                "planned_target": _safe_decimal(pos.get("profit_target")),
                "placed_at": datetime.now(timezone.utc),
                "strategy": pos.get("strategy") or "scalp",
                "cancel_requested": pos.get("status") == "cancel_pending",
            }
        if self._pending_entries:
            logger.info(
                "AutoTrader: reconciled %d pending entries from DB",
                len(self._pending_entries),
            )

    def _recover_orphan_entries(self) -> None:
        """Recover broker-accepted entries lost before their DB commit.

        The unique autopilot tag is the durable correlation key across the
        unavoidable broker-request/database-commit boundary.
        """
        try:
            orders = _normalize_orders(self._broker.fetch_orders())
        except Exception:
            self._execution_halted = True
            logger.exception("AutoTrader: cannot inspect broker orders during startup")
            return
        known = {
            str(p.get("entry_order_id")) for p in auto_position_list()
            if p.get("entry_order_id")
        }
        for order in orders:
            oid = str(order.get("id") or "")
            tag = str(order.get("tag") or "")
            if not oid or oid in known or not (tag.startswith("autopilot:") and tag.endswith(":entry")):
                continue
            status = str(order.get("status", "")).lower()
            if status not in _ACTIVE | _TERMINAL_NO_MORE_FILLS:
                continue
            symbol = str(order.get("symbol") or "").upper()
            side = str(order.get("side") or "")
            qty = int(float(order.get("quantity") or 0))
            price = _safe_decimal(order.get("price") or order.get("avg_fill_price")) or Decimal("0")
            if not symbol or side not in {"buy", "sell_short"} or qty <= 0:
                self._execution_halted = True
                continue
            auto_position_create(
                symbol=symbol, side=side, quantity=qty, entry_order_id=oid,
                profit_target=str(self._profit_target), stop_price="0",
                strategy="recovered", exit_style="broker_oco",
            )
            self._pending_entries[oid] = {
                "symbol": symbol, "side": side, "quantity": qty,
                "entry_price": price, "initial_stop": Decimal("0"),
                "placed_at": datetime.now(timezone.utc), "entry_tag": tag,
                "cancel_requested": False,
            }
            self._execution_halted = True
            journal_add(
                event_type="auto_orphan_recovered", status="attention",
                symbol=symbol, side=side, quantity=qty, order_id=oid,
                reasons=["Broker order existed without a durable local record"],
            )
