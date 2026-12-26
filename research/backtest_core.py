"""
Shared backtest machinery: trading costs, performance statistics, the trial log, reports.

Costs (Costs): every fill pays slippage + half the bid/ask spread on each side, plus a per-share
commission; defaults are deliberately conservative for liquid S&P 500 stocks.

Statistics: CAGR, annualised volatility and Sharpe from periodic returns, maximum drawdown, and
the two overfitting checks from Bailey & López de Prado:
  PSR  probabilistic Sharpe ratio: probability the true Sharpe is above 0, given the sample's
       length, skew and fat tails
  DSR  deflated Sharpe ratio: the same, but against the best Sharpe you'd expect from luck alone
       after trying N variants (so it falls as more variants are tried)

Trial log (research/trials.jsonl, committed): every parameter set ever evaluated, by strategy.
The DSR uses the number of distinct variants in this log, so testing more variants makes every
result harder to pass. Never delete lines from it.
"""
from __future__ import annotations

import json
import math
import os
import statistics
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional

import requests

TRIALS = Path(__file__).parent / "trials.jsonl"
REPORTS = Path(__file__).parent / "reports"
EULER = 0.5772156649015329
N = statistics.NormalDist()


@dataclass
class Costs:
    slippage_bps: float = 5.0           # per side
    half_spread_bps: float = 2.0        # per side (large caps)
    commission_per_share: float = 0.0   # Tradier and Alpaca charge no commission on stocks

    @property
    def per_side(self) -> float:
        return (self.slippage_bps + self.half_spread_bps) / 1e4

    def buy(self, price: float) -> float:
        return price * (1 + self.per_side)

    def sell(self, price: float) -> float:
        return price * (1 - self.per_side)

    def describe(self) -> str:
        return (f"{self.slippage_bps:g} bps slippage + {self.half_spread_bps:g} bps half-spread per side"
                f"{f', ${self.commission_per_share}/share commission' if self.commission_per_share else ', no commission'}")


# ── statistics ───────────────────────────────────────────────────────────────

def _moments(r: List[float]):
    n = len(r)
    mu = sum(r) / n
    sd = statistics.stdev(r) if n > 1 else 0.0
    if sd == 0:
        return mu, sd, 0.0, 3.0
    skew = sum(((x - mu) / sd) ** 3 for x in r) / n
    kurt = sum(((x - mu) / sd) ** 4 for x in r) / n
    return mu, sd, skew, kurt


def sharpe(r: List[float]) -> float:
    """Per-period Sharpe (no risk-free rate)."""
    if len(r) < 2:
        return 0.0
    mu, sd, _, _ = _moments(r)
    return mu / sd if sd else 0.0


def psr(r: List[float], benchmark_sr: float = 0.0) -> Optional[float]:
    """Probability that the true per-period Sharpe exceeds `benchmark_sr`."""
    n = len(r)
    if n < 10:
        return None
    mu, sd, skew, kurt = _moments(r)
    if sd == 0:
        return None
    sr = mu / sd
    denom = math.sqrt(max(1e-12, 1 - skew * sr + (kurt - 1) / 4 * sr * sr))
    return round(N.cdf((sr - benchmark_sr) * math.sqrt(n - 1) / denom), 4)


def expected_max_sharpe(n_trials: int, sharpe_variance: float) -> float:
    """Best per-period Sharpe expected from luck alone among n_trials variants."""
    if n_trials <= 1 or sharpe_variance <= 0:
        return 0.0
    return math.sqrt(sharpe_variance) * ((1 - EULER) * N.inv_cdf(1 - 1 / n_trials)
                                         + EULER * N.inv_cdf(1 - 1 / (n_trials * math.e)))


def dsr(r: List[float], n_trials: int, sharpe_variance: float) -> Optional[float]:
    return psr(r, expected_max_sharpe(n_trials, sharpe_variance))


def max_drawdown(r: Iterable[float]) -> float:
    eq = peak = 1.0
    worst = 0.0
    for x in r:
        eq *= 1 + x
        peak = max(peak, eq)
        worst = min(worst, eq / peak - 1)
    return worst


def metrics(r: List[float], periods_per_year: int = 52) -> dict:
    if not r:
        return {"periods": 0}
    growth = 1.0
    for x in r:
        growth *= 1 + x
    years = len(r) / periods_per_year
    sr = sharpe(r)
    return {"periods": len(r), "total_return_pct": round((growth - 1) * 100, 2),
            "cagr_pct": round((growth ** (1 / years) - 1) * 100, 2) if years > 0 and growth > 0 else None,
            "vol_pct": round(statistics.stdev(r) * math.sqrt(periods_per_year) * 100, 2) if len(r) > 1 else None,
            "sharpe": round(sr * math.sqrt(periods_per_year), 3), "max_drawdown_pct": round(max_drawdown(r) * 100, 2),
            "psr": psr(r)}


def yearly(returns: Dict[str, float]) -> Dict[str, float]:
    """{'YYYY-MM-DD': r} → {'YYYY': compounded %}."""
    out: Dict[str, float] = {}
    for d, x in sorted(returns.items()):
        y = d[:4]
        out[y] = (1 + out.get(y, 0.0)) * (1 + x) - 1
    return {y: round(v * 100, 2) for y, v in out.items()}


def curve(returns: Dict[str, float]) -> List[list]:
    eq, out = 1.0, []
    for d, x in sorted(returns.items()):
        eq *= 1 + x
        out.append([d, round(eq, 5)])
    return out


# ── trial log ────────────────────────────────────────────────────────────────

def log_trials(strategy: str, rows: List[dict]) -> None:
    """Append evaluated variants: [{'params': {...}, 'window': 'YYYY..YYYY', 'sharpe': x, 'periods': n}]."""
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with TRIALS.open("a") as f:
        for row in rows:
            f.write(json.dumps({"at": at, "strategy": strategy, **row}, sort_keys=True) + "\n")


def distinct_trials(strategy: str) -> int:
    if not TRIALS.exists():
        return 0
    seen = set()
    for line in TRIALS.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("strategy") == strategy:
            seen.add(json.dumps(row.get("params"), sort_keys=True))
    return len(seen)


# ── reports ──────────────────────────────────────────────────────────────────

def save_report(report: dict) -> Path:
    REPORTS.mkdir(parents=True, exist_ok=True)
    path = REPORTS / f"{report['strategy']}_{report['created'][:10]}.json"
    path.write_text(json.dumps(report, indent=1, default=str))
    return path


def upload_report(report: dict) -> dict:
    """POST to the trading server (BACKTEST_SERVER_URL or https://stocks.propzeniq.com) with the shared token."""
    server = (os.environ.get("BACKTEST_SERVER_URL", "") or "https://stocks.propzeniq.com").rstrip("/")
    token = os.environ.get("WEEKLY_IMPORT_TOKEN", "").strip() or os.environ.get("WEEKLY_PUSH_TOKEN", "").strip()
    if not token:
        return {"status": "skipped", "detail": "no WEEKLY_IMPORT_TOKEN in .env"}
    r = requests.post(f"{server}/backtest/import", json=report, headers={"X-Weekly-Token": token}, timeout=60)
    return {"status": "ok" if r.status_code == 200 else "failed", "http": r.status_code, "detail": r.text[:200]}


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def asdict_costs(c: Costs) -> dict:
    return {**asdict(c), "per_side_pct": round(c.per_side * 100, 3), "text": c.describe()}
