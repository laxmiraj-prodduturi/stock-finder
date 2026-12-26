"""
Same-rules scorecard: every pick list (local model, Claude, numbers only) is scored the same way
from daily prices (Yahoo), so the comparison is about which stocks were picked, nothing else.

Rules for one pick, matching the paper account as closely as daily bars allow:
  entry   the first day in the entry window whose low reaches the buy limit; fill at the open if
          it opened below the limit, else at the limit. A day that opens at or below the stop is
          skipped (the paper account skips those too).
  exits   later days: an open at or past the stop / target exits at the open; otherwise a low at
          or below the stop exits at the stop, then a high at or above the target exits at the target.
          When one day touches both, the stop is assumed first (daily bars can't tell; conservative).
          On the fill day only the stop is checked, unless the fill was at the open.
  time    still open after the week's last trading day → exit at that day's close ("week_end").
Unfilled picks count as 0%: "return per pick" is the average over every pick in the list.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Dict, List, Optional

import pandas as pd

logger = logging.getLogger(__name__)


def simulate(pick: dict, bars: List[dict], entry_deadline: str, last_day: str) -> dict:
    """bars: [{'date','open','high','low','close'}] for the week's trading days, oldest first."""
    entry, stop, target = pick["entry_limit"], pick["stop"], pick["target"]
    out = {"symbol": pick["symbol"], "filled": False, "fill": None, "exit": None, "reason": None,
           "r": None, "ret_pct": 0.0, "final": False}
    fill = None
    for b in bars:
        d, o, h, l, c = b["date"], b["open"], b["high"], b["low"], b["close"]
        if fill is None:
            if d > entry_deadline:
                out["reason"], out["final"] = "not_filled", True
                return out
            if l > entry or o <= stop:
                continue
            fill = min(o, entry)
            out.update(filled=True, fill=round(fill, 4))
            if l <= stop:
                return _exit(out, fill, stop, stop, "stop")
            if o <= entry and h >= target:
                return _exit(out, fill, stop, target, "target")
            continue
        if o <= stop:
            return _exit(out, fill, stop, o, "stop")
        if o >= target:
            return _exit(out, fill, stop, o, "target")
        if l <= stop:
            return _exit(out, fill, stop, stop, "stop")
        if h >= target:
            return _exit(out, fill, stop, target, "target")
    done = bool(bars) and bars[-1]["date"] >= last_day
    if fill is None:
        out["reason"], out["final"] = ("not_filled", True) if done or (bars and bars[-1]["date"] >= entry_deadline) else ("waiting", False)
        return out
    res = _exit(out, fill, stop, bars[-1]["close"], "week_end" if done else "open")
    res["final"] = done
    return res


def _exit(out: dict, fill: float, stop: float, price: float, reason: str) -> dict:
    risk = fill - stop
    out.update(exit=round(price, 4), reason=reason, final=reason != "open",
               r=round((price - fill) / risk, 3) if risk > 0 else None,
               ret_pct=round((price / fill - 1) * 100, 3))
    return out


def summarize(results: List[dict]) -> dict:
    filled = [r for r in results if r["filled"]]
    rs = [r["r"] for r in filled if r["r"] is not None]
    return {"picks": len(results), "filled": len(filled),
            "wins": sum(1 for r in filled if (r["ret_pct"] or 0) > 0),
            "avg_r": round(sum(rs) / len(rs), 3) if rs else None,
            "return_per_pick_pct": round(sum(r["ret_pct"] or 0 for r in results) / len(results), 3) if results else None,
            "final": all(r["final"] for r in results)}


def score_list(picks: List[dict], bars_by_sym: Dict[str, List[dict]], entry_deadline: str, last_day: str) -> dict:
    results = [simulate(p, bars_by_sym.get(p["symbol"], []), entry_deadline, last_day) for p in picks]
    return {**summarize(results), "trades": results}


# ── data ─────────────────────────────────────────────────────────────────────

def week_bars(symbols: List[str], first: str, last: str) -> Dict[str, List[dict]]:
    """Daily bars from Yahoo for the week's trading days."""
    import yfinance as yf
    out: Dict[str, List[dict]] = {}
    if not symbols:
        return out
    start = date.fromisoformat(first)
    end = date.fromisoformat(last) + timedelta(days=1)
    data = yf.download(sorted(set(symbols)), start=start.isoformat(), end=end.isoformat(), interval="1d",
                       auto_adjust=False, group_by="ticker", threads=True, progress=False)
    multi = isinstance(getattr(data, "columns", None), pd.MultiIndex)
    for sym in set(symbols):
        try:
            # group_by="ticker" gives (ticker, field) columns even for a single symbol
            df = data[sym] if multi else data
        except KeyError:
            continue
        if df is None or df.empty or "Close" not in df.columns:
            continue
        rows = []
        for ts, row in df.dropna(subset=["Close"]).iterrows():
            rows.append({"date": ts.date().isoformat(), "open": float(row["Open"]), "high": float(row["High"]),
                         "low": float(row["Low"]), "close": float(row["Close"])})
        out[sym] = rows
    return out


def spy_return(bars: List[dict]) -> Optional[float]:
    """SPY from the week's first open to the last close available."""
    if not bars:
        return None
    return round((bars[-1]["close"] / bars[0]["open"] - 1) * 100, 3)


def score_week(week_of: str) -> Optional[dict]:
    """Score (or re-score) the latest run's lists for that week and store the results."""
    from api.weekly import plan, store
    lists = [l for l in store.lists_for_week(week_of) if l["status"] == "ready"]
    if not lists:
        return None
    dates = plan.week_dates(date.fromisoformat(week_of))
    if not dates["first"] or date.today().isoformat() < dates["first"]:
        return None
    syms = sorted({p["symbol"] for l in lists for p in l["picks"]} | {"SPY"})
    bars = week_bars(syms, dates["first"], dates["last"])
    spy = spy_return(bars.get("SPY", []))
    out = {}
    for l in lists:
        sc = score_list(l["picks"], bars, dates["entry_deadline"], dates["last"])
        sc["spy_pct"] = spy
        store.set_score(l["id"], sc)
        out[l["source"]] = sc
    return out
