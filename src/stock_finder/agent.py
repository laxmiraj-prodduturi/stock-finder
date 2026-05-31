"""Agentic scanner: Claude Haiku decides what data to fetch and reasons about it."""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import anthropic
import pandas as pd

from .config import ScanConfig, ScanMode
from .data_providers import MarketDataProvider, NewsProvider
from .model import Bias, Outcome, PositionRecommendation, ScanResult, SignalValues, TickerOutcome
from .scanner import Scanner
from .utils import normalize_ticker

logger = logging.getLogger(__name__)

_MODEL = "claude-haiku-4-5-20251001"
_MAX_ROUNDS = 8

# ── System prompt (cached — all tickers in a session share this) ──────────────
_SYSTEM = """\
You are an expert day trading opportunity scanner. For each ticker you receive, use the tools \
to gather market data and compute technical signals, then return a structured JSON assessment.

Required workflow (always in this order):
1. fetch_market_snapshot(ticker) — always first
2. compute_technical_signals(ticker) — always second
3. fetch_news(ticker) — call this if you want catalyst context; skip it to save time

Scoring 0–100:
- Volume 40 pts: RVOL ≥ 3× = 40 pts, scales linearly (1.5× = 20 pts, 0× = 0 pts)
- Technical 40 pts: +13.3 per indicator in "above" state (VWAP, 9 EMA, 20 EMA); "near" = +6.7
- Catalyst 20 pts: +8 earnings, +4 SEC filing, +4 news_count > 1, +4 analyst action

Gate checks — all must pass for gate_pass = true:
- rvol ≥ 1.5
- atr ≥ 0.50
- avg_daily_volume ≥ 500000
- last_price ≥ 5.00

Bias: LONG if above VWAP AND above 9 EMA; SHORT if below both; else NEUTRAL

Position (only when gate_pass AND bias ≠ NEUTRAL AND score ≥ 60):
- entry = last_price (rounded to 2 dp)
- stop_distance = round(atr × 0.75, 2)
- LONG: stop_loss = entry − stop_distance, target = entry + stop_distance × 2
- SHORT: stop_loss = entry + stop_distance, target = entry − stop_distance × 2
- Skip long if RSI > 75; skip short if RSI < 25
- risk_per_share = abs(entry − stop_loss), reward_per_share = abs(target − entry), risk_reward_ratio = 2.0

Output ONLY this JSON — no prose, no markdown fences:
{
  "score": 0,
  "bias": "NEUTRAL",
  "gate_pass": false,
  "gate_fail_reasons": [],
  "rationale": "one to two sentences",
  "signals": {
    "last_price": null, "rvol": null, "rsi": null, "atr": null, "gap_pct": null,
    "price_vs_vwap": null, "price_vs_9ema": null, "price_vs_20ema": null,
    "avg_daily_volume": null, "premarket_volume": null,
    "news_count": 0, "earnings_flag": false, "sec_filing_flag": false, "analyst_action": null
  },
  "position": {
    "take_position": false, "skip_reason": null, "direction": null,
    "entry": null, "stop_loss": null, "target": null,
    "risk_per_share": null, "reward_per_share": null, "risk_reward_ratio": null
  }
}"""

_TOOLS: List[Dict] = [
    {
        "name": "fetch_market_snapshot",
        "description": (
            "Fetch historical daily OHLCV data and the current pre-market or intraday snapshot "
            "for a ticker. Always call this first. Returns price, volume, and historical context."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "ticker": {"type": "string", "description": "Stock ticker symbol, e.g. AAPL"},
            },
            "required": ["ticker"],
        },
    },
    {
        "name": "compute_technical_signals",
        "description": (
            "Compute ATR, RVOL, RSI-14, VWAP position, 9/20 EMA positions, and gap % "
            "from the fetched market data. Requires fetch_market_snapshot to be called first."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "ticker": {"type": "string", "description": "Stock ticker symbol"},
            },
            "required": ["ticker"],
        },
    },
    {
        "name": "fetch_news",
        "description": (
            "Fetch recent news headlines and catalyst events: earnings dates, SEC filings, "
            "and analyst upgrades/downgrades."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "ticker": {"type": "string", "description": "Stock ticker symbol"},
                "hours": {
                    "type": "integer",
                    "description": "Hours of history to search (default 24)",
                    "default": 24,
                },
            },
            "required": ["ticker"],
        },
    },
]


class AgentScanner:
    """Drop-in replacement for Scanner that uses Claude Haiku as the reasoning engine."""

    def __init__(
        self,
        market_provider: MarketDataProvider,
        news_provider: NewsProvider,
    ) -> None:
        self._market = market_provider
        self._news = news_provider
        self._scanner = Scanner(market_provider, news_provider)
        self._client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from env

    # ── Public API ────────────────────────────────────────────────────────────

    def run(self, config: ScanConfig) -> ScanResult:
        if config.mode == ScanMode.BASKET_UPDATE:
            raise ValueError("ScanMode.BASKET_UPDATE is not supported by AgentScanner.")

        result = ScanResult(config=config, timestamp=datetime.now(timezone.utc).isoformat())
        outcomes = []

        for raw_symbol in config.basket:
            ticker = normalize_ticker(raw_symbol)
            outcome = self.evaluate_ticker(ticker, config)
            outcomes.append(outcome)

        gated = [o for o in outcomes if o.gate_pass]
        no_setup = [o for o in outcomes if not o.gate_pass]
        gated.sort(key=lambda o: o.score, reverse=True)

        top_picks = gated[: config.max_top_picks]
        watchlist = gated[config.max_top_picks : config.output_limit]
        for o in watchlist:
            o.outcome = Outcome.WATCHLIST

        result.top_picks = top_picks
        result.watchlist = watchlist
        result.no_setup = no_setup
        return result

    def evaluate_ticker(self, ticker: str, config: ScanConfig) -> TickerOutcome:
        """Run the agentic loop for a single ticker, falling back to rules on error."""
        cache: Dict[str, Any] = {}
        messages: List[Dict] = [
            {
                "role": "user",
                "content": (
                    f"Analyze {ticker} for a day trading opportunity. "
                    f"Scan mode: {config.mode.value}."
                ),
            }
        ]

        try:
            for _round in range(_MAX_ROUNDS):
                response = self._client.messages.create(
                    model=_MODEL,
                    max_tokens=1024,
                    system=[
                        {
                            "type": "text",
                            "text": _SYSTEM,
                            "cache_control": {"type": "ephemeral"},
                        }
                    ],
                    tools=_TOOLS,
                    messages=messages,
                )

                messages.append({"role": "assistant", "content": response.content})

                if response.stop_reason == "end_turn":
                    return self._parse_outcome(ticker, response, cache, config)

                if response.stop_reason == "tool_use":
                    tool_results = []
                    for block in response.content:
                        if block.type == "tool_use":
                            result = self._dispatch(
                                block.name, block.input, ticker, config, cache
                            )
                            tool_results.append(
                                {
                                    "type": "tool_result",
                                    "tool_use_id": block.id,
                                    "content": json.dumps(result, default=str),
                                }
                            )
                    messages.append({"role": "user", "content": tool_results})

        except anthropic.APIError as exc:
            logger.warning("Anthropic API error for %s: %s — falling back to rules", ticker, exc)
        except Exception as exc:
            logger.warning("Agent loop failed for %s: %s — falling back to rules", ticker, exc)

        return self._scanner.evaluate_ticker(ticker, config)

    # ── Tool dispatch ─────────────────────────────────────────────────────────

    def _dispatch(
        self,
        name: str,
        inputs: Dict[str, Any],
        ticker: str,
        config: ScanConfig,
        cache: Dict[str, Any],
    ) -> Dict[str, Any]:
        try:
            if name == "fetch_market_snapshot":
                return self._tool_snapshot(inputs["ticker"], config, cache)
            if name == "compute_technical_signals":
                return self._tool_signals(inputs["ticker"], config, cache)
            if name == "fetch_news":
                return self._tool_news(inputs["ticker"], int(inputs.get("hours", 24)))
            return {"error": f"Unknown tool: {name}"}
        except Exception as exc:
            logger.debug("Tool %s raised: %s", name, exc)
            return {"error": str(exc)}

    def _tool_snapshot(
        self, ticker: str, config: ScanConfig, cache: Dict
    ) -> Dict[str, Any]:
        historical = self._market.fetch_historical_ohlcv(ticker, config.historical_days, "1d")
        premarket = self._market.fetch_premarket_snapshot(ticker)
        intraday = (
            self._market.fetch_intraday_ohlcv(ticker, config.intraday_interval)
            if config.mode == ScanMode.INTRADAY
            else pd.DataFrame()
        )
        cache["historical"] = historical
        cache["premarket"] = premarket
        cache["intraday"] = intraday

        out: Dict[str, Any] = {"ticker": ticker}

        if premarket:
            out["last_price"] = premarket.get("last_price")
            out["premarket_price"] = premarket.get("pre_market_price")
            out["premarket_volume"] = premarket.get("pre_market_volume")

        if not historical.empty:
            if "Close" in historical.columns:
                closes = historical["Close"]
                out["prev_close"] = float(closes.iloc[-1])
                out["high_30d"] = float(closes.tail(30).max())
                out["low_30d"] = float(closes.tail(30).min())
            if "Volume" in historical.columns:
                out["avg_daily_volume_20d"] = int(historical["Volume"].tail(20).mean())

        if not intraday.empty:
            if "Close" in intraday.columns:
                out["last_price"] = float(intraday["Close"].iloc[-1])
            if "Volume" in intraday.columns:
                out["today_volume"] = int(intraday["Volume"].sum())
            out["intraday_bars"] = len(intraday)

        return out

    def _tool_signals(
        self, ticker: str, config: ScanConfig, cache: Dict
    ) -> Dict[str, Any]:
        if "historical" not in cache:
            return {"error": "Call fetch_market_snapshot before compute_technical_signals."}

        sv = SignalValues()
        self._scanner.populate_signals(
            sv,
            cache["historical"],
            cache.get("intraday", pd.DataFrame()),
            cache.get("premarket", {}),
        )
        cache["signals"] = sv  # saved so _parse_outcome can use it for display

        return {
            "last_price": sv.last_price,
            "rvol": sv.rvol,
            "rsi": sv.rsi,
            "atr": sv.atr,
            "gap_pct": sv.gap_pct,
            "price_vs_vwap": sv.price_vs_vwap,
            "price_vs_9ema": sv.price_vs_9ema,
            "price_vs_20ema": sv.price_vs_20ema,
            "avg_daily_volume": sv.avg_daily_volume,
            "premarket_volume": sv.premarket_volume,
            "intraday_volume_trend": sv.intraday_volume_trend,
        }

    def _tool_news(self, ticker: str, hours: int = 24) -> Dict[str, Any]:
        news = self._news.fetch_news(ticker, hours=hours)
        earnings = self._news.fetch_earnings_event(ticker)
        filings = self._news.fetch_sec_filings(ticker)
        analysts = self._news.fetch_analyst_actions(ticker)
        return {
            "news_count": len(news),
            "headlines": [n.get("title", "") for n in news[:5]],
            "earnings_flag": earnings is not None,
            "earnings_date": str(earnings) if earnings else None,
            "sec_filing_flag": len(filings) > 0,
            "analyst_action": analysts[0].get("action") if analysts else None,
        }

    # ── Response parsing ──────────────────────────────────────────────────────

    def _parse_outcome(
        self,
        ticker: str,
        response: Any,
        cache: Dict,
        config: ScanConfig,
    ) -> TickerOutcome:
        text = "".join(
            block.text for block in response.content if hasattr(block, "text")
        )

        data: Dict[str, Any] = {}
        try:
            # Find all top-level JSON objects and pick the last one (Claude's final answer)
            matches = list(re.finditer(r"\{[\s\S]*?\}", text))
            raw_json = None
            for m in reversed(matches):
                candidate = m.group()
                try:
                    parsed = json.loads(candidate)
                    if "bias" in parsed or "score" in parsed:
                        raw_json = parsed
                        break
                except json.JSONDecodeError:
                    continue
            if raw_json is None:
                # Fallback: take the outermost braces as before
                outer = re.search(r"\{[\s\S]*\}", text)
                if outer:
                    raw_json = json.loads(outer.group())
            data = raw_json or {}
        except json.JSONDecodeError as exc:
            logger.warning("JSON parse failed for %s (%s) — falling back to rules", ticker, exc)
            return self._scanner.evaluate_ticker(ticker, config)

        # Use the Python-computed signals for accurate display values
        signals: SignalValues = cache.get("signals", SignalValues())

        # Overlay any news fields Claude included in its signals dict
        sig_json = data.get("signals", {})
        if sig_json:
            signals.news_count = sig_json.get("news_count") or signals.news_count
            signals.earnings_flag = sig_json.get("earnings_flag") or signals.earnings_flag
            signals.sec_filing_flag = sig_json.get("sec_filing_flag") or signals.sec_filing_flag
            signals.analyst_action = sig_json.get("analyst_action") or signals.analyst_action

        bias_str = data.get("bias", "NEUTRAL")
        try:
            bias = Bias(bias_str)
        except ValueError:
            bias = Bias.NEUTRAL

        pos = data.get("position", {})
        position = PositionRecommendation(
            take_position=bool(pos.get("take_position", False)),
            skip_reason=pos.get("skip_reason"),
            direction=pos.get("direction"),
            entry=_to_float(pos.get("entry")),
            stop_loss=_to_float(pos.get("stop_loss")),
            target=_to_float(pos.get("target")),
            risk_per_share=_to_float(pos.get("risk_per_share")),
            reward_per_share=_to_float(pos.get("reward_per_share")),
            risk_reward_ratio=_to_float(pos.get("risk_reward_ratio")),
        )

        gate_pass = bool(data.get("gate_pass", False))
        score = float(data.get("score", 0))

        return TickerOutcome(
            ticker=ticker,
            score=score,
            bias=bias,
            outcome=Outcome.TOP_PICK if gate_pass else Outcome.NO_SETUP,
            gate_pass=gate_pass,
            gate_fail_reasons=data.get("gate_fail_reasons", []),
            signals=signals,
            rationale=data.get("rationale", ""),
            position=position,
        )


# ── Helpers ───────────────────────────────────────────────────────────────────

def _to_float(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None
