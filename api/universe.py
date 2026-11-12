"""
Universe discovery for Daily Picks: which stocks are in play today.

Sources, in order of preference:
  1. Alpaca screener — most-actives (by volume and by trade count) and top
     gainers/losers. Freshness depends on the account's data entitlement, so
     the snapshot reports the observed `last_updated` age rather than assuming
     a delay. Movers reset at the open.
     Pre-market, the screener still shows the previous session, so a gapper
     scan is added: IEX snapshots across the S&P 1500 plus the previous
     session's active names, ranked by gap. IEX trades only from 8:00 ET, so
     names that moved 4:00–8:00 ET without trading on IEX are missed.
  2. Yahoo screener (yfinance) — most_actives, day_gainers, day_losers.
  3. The fixed watchlist.

Discovered names then go through a cheap pre-filter on one batch of real-time
Tradier quotes (common stock only, no warrants/units/rights, price limits,
fresh last trade, real dollar volume today) before the full eligibility
pipeline in api/daily_picks.py runs on the survivors.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
import time as _time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

from api import daily_picks as dp

logger = logging.getLogger(__name__)

# Pre-filter defaults
MIN_PRICE = 5.0                         # SEC "penny stock" line; AutoPilot enforces it again at order time
# Tradier exchange codes for over-the-counter quotes (OTCBB, other OTC):
# thin, loosely regulated, and where most penny stocks trade
OTC_EXCHANGES = {"U", "V"}
MIN_TODAY_DOLLAR_VOLUME = 5_000_000     # $ traded so far today (while open)
MAX_QUOTE_AGE_SECONDS = 600             # last trade older than this while open → stale/halted
MAX_CANDIDATES = 60                     # cap before the (slower) bar downloads
GAPPER_SCAN_FILE = Path(__file__).parent / "data" / "sp1500.txt"
MAX_GAPPERS = 100

# Share-class suffixes like BRK.B are fine; these suffixes mark warrants,
# units, rights and preferreds.
_NOT_COMMON_SUFFIX = re.compile(r"\.(WS|WT|W|U|UN|R|RT|P[A-Z]?)$", re.IGNORECASE)
_NOT_COMMON = re.compile(
    r"\b(warrants?|rights?|units?|preferred|pfd|notes?|debentures?|acquisition corp\w*)\b",
    re.IGNORECASE,
)


@dataclass
class Discovery:
    symbols: Dict[str, List[str]] = field(default_factory=dict)  # symbol → source tags
    source: str = "watchlist"            # alpaca | yahoo | watchlist
    as_of: Optional[str] = None          # screener last_updated (UTC ISO), if known
    note: Optional[str] = None
    # Pre-market only: latest IEX trade price per gapper (Tradier's 'last' may
    # not reflect pre-market trades)
    prices: Dict[str, float] = field(default_factory=dict)
    fallback_reasons: List[str] = field(default_factory=list)

    def add(self, symbol: str, tag: str) -> None:
        if not symbol:
            return
        tags = self.symbols.setdefault(symbol.upper(), [])
        if tag not in tags:
            tags.append(tag)


def from_alpaca(alpaca, now: datetime) -> Discovery:
    d = Discovery(source="alpaca")
    by_vol, updated = alpaca.most_actives(by="volume", top=100)
    by_trades, _ = alpaca.most_actives(by="trades", top=100)
    gainers, losers, mv_updated = alpaca.movers(top=50)
    for r in by_vol:
        d.add(r.get("symbol"), "most active (volume)")
    for r in by_trades:
        d.add(r.get("symbol"), "most active (trades)")
    for r in gainers:
        d.add(r.get("symbol"), "top gainer")
    for r in losers:
        d.add(r.get("symbol"), "top loser")
    d.as_of = mv_updated or updated
    as_of = parse_utc(d.as_of)
    if as_of and as_of.astimezone(dp.ET).date() != now.astimezone(dp.ET).date():
        d.note = "Screener still shows the previous session (it resets at the open)"
    return d


def parse_utc(stamp: Optional[str]) -> Optional[datetime]:
    """Parse Alpaca's RFC3339 timestamps (which carry nanoseconds)."""
    if not stamp:
        return None
    try:
        return datetime.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def scan_symbols(extra: List[str]) -> List[str]:
    """S&P 1500 (Alpaca/Tradier dot style, e.g. BRK.B) plus `extra`."""
    base = []
    if GAPPER_SCAN_FILE.exists():
        base = [t.replace("-", ".") for t in GAPPER_SCAN_FILE.read_text().split() if t]
    return sorted(set(base) | set(extra))


def premarket_gappers(alpaca, symbols: List[str], now: datetime, top: int = MAX_GAPPERS) -> Discovery:
    """Rank `symbols` by gap from the last close to today's latest IEX trade."""
    d = Discovery(source="alpaca")
    today = now.astimezone(dp.ET).date()
    rows = []
    for sym, snap in alpaca.snapshots(symbols, feed="iex").items():
        trade = snap.get("latestTrade") or {}
        t, price = parse_utc(trade.get("t")), trade.get("p")
        if not t or not price or t.astimezone(dp.ET).date() != today:
            continue  # no trade yet today
        ref = None
        for key in ("dailyBar", "prevDailyBar"):  # most recent session before today
            bar = snap.get(key) or {}
            bt = parse_utc(bar.get("t"))
            if bt and bt.astimezone(dp.ET).date() < today and bar.get("c"):
                ref = float(bar["c"])
                break
        if ref:
            rows.append((abs(price / ref - 1), sym, float(price)))
    for _, sym, price in sorted(rows, reverse=True)[:top]:
        d.add(sym, "pre-market gapper")
        d.prices[sym] = price
    return d


def from_yahoo() -> Discovery:
    import yfinance as yf
    d = Discovery(source="yahoo")
    for query, tag in [("most_actives", "most active"), ("day_gainers", "top gainer"),
                       ("day_losers", "top loser")]:
        res = yf.screen(query, count=100)
        for q in res.get("quotes", []):
            d.add(q.get("symbol"), tag)
    return d


def from_watchlist(watchlist: List[dict]) -> Discovery:
    d = Discovery(source="watchlist")
    for row in watchlist:
        d.add(row["symbol"], "watchlist")
    return d


def discover(alpaca, watchlist: List[dict], now: datetime, source: str = "auto") -> Discovery:
    """Try the requested source(s) in order; never raises."""
    if dp.session_phase(now) == "premarket" and alpaca is not None and source in ("auto", "alpaca"):
        try:
            prior = from_alpaca(alpaca, now)
            gaps = premarket_gappers(alpaca, scan_symbols(list(prior.symbols)), now)
            for sym, tags in prior.symbols.items():
                for tag in tags:
                    gaps.add(sym, f"{tag} (prev session)")
            gaps.as_of = prior.as_of
            gaps.note = ("Pre-market: gappers from IEX trades (from 8:00 ET; earlier movers not covered); "
                         "screener lists are from the previous session")
            if gaps.symbols:
                return gaps
        except Exception as exc:
            logger.warning("pre-market gapper scan failed: %s", _describe(exc))
    order = {"auto": ["alpaca", "yahoo", "watchlist"], "alpaca": ["alpaca", "watchlist"],
             "yahoo": ["yahoo", "watchlist"], "watchlist": ["watchlist"]}.get(source, ["watchlist"])
    errors = []
    for name in order:
        try:
            if name == "alpaca":
                if alpaca is None:
                    errors.append("alpaca: no API keys")
                    continue
                d = from_alpaca(alpaca, now)
            elif name == "yahoo":
                d = from_yahoo()
            else:
                d = from_watchlist(watchlist)
            if d.symbols:
                d.fallback_reasons = errors
                if errors:
                    d.note = "; ".join(filter(None, [d.note, "fell back after " + ", ".join(errors)]))
                return d
            errors.append(f"{name}: empty")
        except Exception as exc:
            logger.warning("universe discovery via %s failed: %s", name, _describe(exc))
            errors.append(f"{name}: {_describe(exc)}")
    d = from_watchlist(watchlist)
    d.fallback_reasons = errors
    return d


def _describe(exc: Exception) -> str:
    """Error type plus HTTP status — never the message (it can contain URLs)."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return f"{type(exc).__name__}" + (f" (HTTP {status})" if status else "")


# ── Pre-filter on real-time quotes ────────────────────────────────────────────

def prefilter(
    discovery: Discovery,
    quotes: Dict[str, dict],
    *,
    phase: str,
    max_price: float,
    min_price: float = MIN_PRICE,
    min_today_dollar_volume: float = MIN_TODAY_DOLLAR_VOLUME,
    max_candidates: int = MAX_CANDIDATES,
    now_epoch: Optional[float] = None,
):
    """Return (survivors: list[symbol], reasons: Counter of exclusion reasons).

    Survivors are ordered by activity (today's $ volume while open/closed,
    absolute % change pre-market) and capped at `max_candidates`.
    """
    now_epoch = now_epoch if now_epoch is not None else _time.time()
    reasons: Counter = Counter()
    keep = []
    for sym in discovery.symbols:
        q = quotes.get(sym)
        if not q:
            reasons["no quote"] += 1
            continue
        qtype = (q.get("type") or "stock").lower()
        if qtype != "stock":
            reasons[f"not a common stock ({qtype})"] += 1
            continue
        if _NOT_COMMON.search(q.get("description") or "") or _NOT_COMMON_SUFFIX.search(sym):
            reasons["warrant / unit / right / preferred"] += 1
            continue
        if str(q.get("exch") or "").upper() in OTC_EXCHANGES:
            reasons["OTC listing"] += 1
            continue
        nq = dp.normalize_quote(q)
        last = nq["last"]
        if not last:
            reasons["no price"] += 1
            continue
        if last < min_price:
            reasons[f"price under ${min_price:.0f}"] += 1
            continue
        if last > max_price:
            reasons[f"price over ${max_price:.0f}"] += 1
            continue
        if phase == "open":
            td = q.get("trade_date")
            if td and now_epoch - float(td) / 1000 > MAX_QUOTE_AGE_SECONDS:
                reasons["stale last trade (halted?)"] += 1
                continue
            if nq["volume"] * last < min_today_dollar_volume:
                reasons["thin dollar volume today"] += 1
                continue
        if phase == "premarket":
            prev = nq["prevclose"]
            activity = abs(last - prev) / prev if prev else 0.0
        else:
            activity = nq["volume"] * last
        keep.append((activity, sym))

    keep.sort(reverse=True)
    if len(keep) > max_candidates:
        reasons["outside top candidates by activity"] += len(keep) - max_candidates
    return [s for _, s in keep[:max_candidates]], reasons
