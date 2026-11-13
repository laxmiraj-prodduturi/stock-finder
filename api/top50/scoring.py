"""
Top 50 scoring: Yahoo screener quote + Finnhub fundamentals → metrics →
filters → numbers-based reference score out of 100.

Pure functions, no I/O. Weights follow the research prompt:
  Sector tailwind 25 | Growth 20 | Quality 20 | Moat 15 | Management 10 | Valuation 10

Where each figure comes from
- Finnhub /stock/metric: 3- and 5-year revenue and EPS growth, 5-year FCF
  growth, ROE, interest coverage, P/E, PEG, EV/EBITDA, debt/equity, and
  year-by-year ROIC, ROE, margins and FCF margin with fiscal period dates.
- Yahoo screener: price, market cap, forward P/E, listing date.
The reference score is a mechanical baseline. Claude makes the actual picks
and scores (ai_pick.py); this score is shown next to Claude's and is used
for the fallback list when Claude is unavailable. "Moat" and "management"
here are proxies (margin level/stability, ROIC persistence); there is no
insider or governance data in this source, so management is mostly neutral.
"""
from __future__ import annotations

import statistics
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

# ── Hard filters (exclusions from the prompt) ────────────────────────────────
MIN_MARKET_CAP = 1e9          # no micro/penny names; small caps are $1–2B
MIN_PRICE = 5.0
MIN_LISTED_YEARS = 2.0        # no IPOs under two years old
MIN_REV_CAGR = 0.15           # prompt: revenue CAGR ≥ 15%
MIN_RETURN_ON_CAPITAL = 0.15  # prompt: ROE / ROIC ≥ 15% on a sustained basis
# Near-miss: misses exactly ONE criterion by a small margin. Only ~20–25 S&P 1500
# theme stocks pass all three at once, so near-misses fill the list (flagged).
NEAR_REV_CAGR = 0.10
NEAR_RETURN_ON_CAPITAL = 0.12
NEAR_DE_FLOOR = 1.0           # near-miss debt/equity: up to max(1.0, 1.5 × theme limit)
EXCLUDED_INDUSTRIES = {"Tobacco"}

LARGE_CAP = 10e9
MID_CAP = 2e9

WEIGHTS = {"sector": 25, "growth": 20, "quality": 20, "moat": 15, "management": 10, "valuation": 10}


# ── helpers ──────────────────────────────────────────────────────────────────

def _lin(x: Optional[float], lo: float, hi: float, pts: float) -> float:
    """0 at x<=lo, pts at x>=hi, linear between."""
    if x is None:
        return 0.0
    if hi == lo:
        return pts if x >= hi else 0.0
    return max(0.0, min(pts, (x - lo) / (hi - lo) * pts))


def _n(v) -> Optional[float]:
    """Numeric field from Yahoo, or None (Yahoo sometimes sends 'Infinity' or text)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if v == v and abs(v) != float("inf") else None


def _fy(date_str: str) -> str:
    return "FY" + date_str[:4]


def _pp(x: Optional[float]) -> str:
    return "N/A" if x is None else f"{x * 100:.1f}%"


# ── metrics ──────────────────────────────────────────────────────────────────

def _pct(v) -> Optional[float]:
    """Finnhub sends growth/return/margin metrics in percent (16.1 = 16.1%)."""
    v = _n(v)
    return None if v is None else v / 100.0


def _vals(points: Optional[List[list]], years: int = 5) -> List[float]:
    return [v for _, v in (points or [])[-years:] if _n(v) is not None]


def compute_metrics(quote: dict, fh: Optional[dict], now: Optional[datetime] = None) -> dict:
    """Flatten a screener quote + Finnhub data into the metrics the rules use. Missing → None."""
    now = now or datetime.now(timezone.utc)
    fm = (fh or {}).get("metric") or {}
    ser = (fh or {}).get("series") or {}
    m: dict = {}

    m["name"] = quote.get("longName") or quote.get("shortName")
    m["industry"] = quote.get("industry")
    m["quote_type"] = quote.get("quoteType")
    m["market_cap"] = _n(quote.get("marketCap"))
    m["price"] = _n(quote.get("regularMarketPrice"))
    t = _n(quote.get("regularMarketTime"))
    m["price_date"] = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d") if t else None
    first_trade = _n(quote.get("firstTradeDateMilliseconds"))
    m["listed_years"] = ((now.timestamp() * 1000 - first_trade) / (365.25 * 86400000)) if first_trade else None

    periods = sorted({p for k in ser for p, _ in ser[k]})
    m["latest_fy"] = periods[-1] if periods else None
    fy = f"FY{m['latest_fy'][:4]}" if m["latest_fy"] else "latest FY"

    m["rev_cagr"] = _pct(fm.get("revenueGrowth3Y"))
    m["rev_cagr_span"] = f"3 yrs to {fy}" if m["rev_cagr"] is not None else None
    m["rev_cagr_5y"] = _pct(fm.get("revenueGrowth5Y"))
    m["revenue_ttm_growth"] = _pct(fm.get("revenueGrowthTTMYoy"))
    m["eps_cagr"] = _pct(fm.get("epsGrowth3Y"))
    m["eps_cagr_5y"] = _pct(fm.get("epsGrowth5Y"))
    m["fcf_cagr"] = _pct(fm.get("focfCagr5Y"))

    fcf = _vals(ser.get("fcfMargin"))
    m["fcf_margin"] = fcf[-1] if fcf else None
    m["fcf_latest"] = m["fcf_margin"]  # sign of the latest annual free cash flow
    m["fcf_years"] = len(fcf)
    m["fcf_positive_years"] = sum(1 for v in fcf if v > 0)

    gm, om = _vals(ser.get("grossMargin")), _vals(ser.get("operatingMargin"))
    m["gross_margin"] = _pct(fm.get("grossMarginTTM")) if fm.get("grossMarginTTM") is not None else (gm[-1] if gm else None)
    m["gross_margin_change"] = (gm[-1] - gm[0]) if len(gm) >= 2 else None
    m["gross_margin_std"] = statistics.pstdev(gm) if len(gm) >= 3 else None
    m["op_margin"] = _pct(fm.get("operatingMarginTTM")) if fm.get("operatingMarginTTM") is not None else (om[-1] if om else None)
    m["op_margin_change"] = (om[-1] - om[0]) if len(om) >= 2 else None

    roic = _vals(ser.get("roic"))
    m["roic_latest"] = roic[-1] if roic else None
    m["roic_avg"] = statistics.fmean(roic) if roic else _pct(fm.get("roi5Y"))
    m["roic_min"] = min(roic) if roic else None
    m["roic_years"] = len(roic)
    roe = _vals(ser.get("roe"))
    m["roe_avg"] = _pct(fm.get("roe5Y")) if fm.get("roe5Y") is not None else (statistics.fmean(roe) if roe else None)
    m["roe_ttm"] = _pct(fm.get("roeTTM"))

    de = _n(fm.get("totalDebt/totalEquityAnnual"))
    if de is None:
        dser = _vals(ser.get("totalDebtToEquity"), 1)
        de = dser[-1] if dser else None
    m["negative_equity"] = de is not None and de < 0
    m["debt_to_equity"] = de if de is not None and de >= 0 else None
    m["interest_coverage"] = _n(fm.get("netInterestCoverageAnnual"))
    m["share_change_annual"] = None  # not in this data source

    m["pe"] = _n(fm.get("peTTM")) or _n(quote.get("trailingPE"))
    m["forward_pe"] = _n(quote.get("forwardPE"))
    m["peg"] = _n(fm.get("pegTTM"))
    m["ev_ebitda"] = _n(fm.get("evEbitdaTTM"))
    m["insider_pct"] = None       # not in this data source
    m["governance_risk"] = None   # not in this data source
    return m


# ── filters ──────────────────────────────────────────────────────────────────

def _checks(m: dict, theme: Optional[dict]) -> List[tuple]:
    """[(hard, text, near)] for every filter this stock fails; near = within the near-miss margin.

    hard = exclusion (never a candidate). Soft = the prompt's screening
    criteria (growth, return on capital, leverage): the numbers-based list
    treats them as filters too, the AI review sees them as pass/fail facts.
    """
    f: List[tuple] = []
    if theme is None:
        f.append((True, False, f"industry '{m.get('industry') or 'unknown'}' is not in a selected theme"))
    if m.get("quote_type") not in (None, "EQUITY"):
        f.append((True, False, f"not a common stock ({m.get('quote_type')})"))
    if (m.get("industry") or "") in EXCLUDED_INDUSTRIES:
        f.append((True, False, f"excluded industry ({m['industry']})"))
    if m.get("market_cap") is None or m["market_cap"] < MIN_MARKET_CAP:
        f.append((True, False, f"market cap below ${MIN_MARKET_CAP / 1e9:.0f}B"))
    if m.get("price") is None or m["price"] < MIN_PRICE:
        f.append((True, False, f"price below ${MIN_PRICE:.0f}"))
    if m.get("listed_years") is not None and m["listed_years"] < MIN_LISTED_YEARS:
        f.append((True, False, "listed for less than 2 years"))
    if m.get("rev_cagr") is None:
        f.append((True, False, "3-yr revenue growth unverified (no Finnhub data)"))
    elif m["rev_cagr"] < MIN_REV_CAGR:
        f.append((False, m["rev_cagr"] >= NEAR_REV_CAGR,
                  f"revenue CAGR {_pp(m['rev_cagr'])} ({m['rev_cagr_span']}) below {MIN_REV_CAGR:.0%}"))
    rc = max([x for x in (m.get("roic_avg"), m.get("roe_avg")) if x is not None], default=None)
    if rc is None:
        f.append((True, False, "ROIC/ROE unverified"))
    elif rc < MIN_RETURN_ON_CAPITAL:
        f.append((False, rc >= NEAR_RETURN_ON_CAPITAL,
                  f"average ROIC/ROE {_pp(rc)} below {MIN_RETURN_ON_CAPITAL:.0%}"))
    if m.get("negative_equity"):
        f.append((True, False, "negative shareholders' equity"))
    max_de = (theme or {}).get("max_de", 0.5)
    if m.get("debt_to_equity") is not None and m["debt_to_equity"] > max_de:
        f.append((False, m["debt_to_equity"] <= max(NEAR_DE_FLOOR, 1.5 * max_de),
                  f"debt/equity {m['debt_to_equity']:.2f} above {max_de:.2f} limit for this theme"))
    if m.get("fcf_latest") is None:
        f.append((True, False, "free cash flow unverified (no Finnhub data)"))
    elif m["fcf_latest"] <= 0:
        f.append((True, False, f"free cash flow negative in {_fy(m['latest_fy'] or '0000')}"))
    return f


def gate_failures(m: dict, theme: Optional[dict]) -> List[str]:
    """Every failed filter, hard or soft. Empty list = passes all."""
    return [t for _, _, t in _checks(m, theme)]


def hard_failures(m: dict, theme: Optional[dict]) -> List[str]:
    return [t for hard, _, t in _checks(m, theme) if hard]


def soft_failures(m: dict, theme: Optional[dict]) -> List[str]:
    return [t for hard, _, t in _checks(m, theme) if not hard]


def classify(m: dict, theme: Optional[dict]) -> tuple:
    """('pass' | 'near_miss' | 'fail', blocking failures, near-miss failures).

    pass: every filter passes. near_miss: hard exclusions pass and exactly one
    screening criterion is missed, within the near-miss margin. fail: anything else.
    """
    checks = _checks(m, theme)
    hard = [t for h, _, t in checks if h]
    soft = [(near, t) for h, near, t in checks if not h]
    if hard:
        return "fail", hard + [t for _, t in soft], []
    if not soft:
        return "pass", [], []
    if len(soft) == 1 and soft[0][0]:
        return "near_miss", [], [soft[0][1]]
    return "fail", [t for _, t in soft], []


# ── score ────────────────────────────────────────────────────────────────────

def score(m: dict, theme: dict, peer_ev_ebitda: Optional[float]) -> dict:
    """{'total', 'components': {name: pts}, 'notes': {name: why}, 'flags': [...]}"""
    c: Dict[str, float] = {}
    why: Dict[str, str] = {}
    flags: List[str] = []

    # Sector tailwind (opinion, from themes.py)
    c["sector"] = float(theme["tailwind_points"])
    why["sector"] = f"{theme['name']} (conviction #{theme['rank']})"

    # Growth 20: revenue CAGR 14 + earnings/FCF trend 6
    g = _lin(m.get("rev_cagr"), 0.10, 0.35, 14)
    trend = 0.0
    for x in (m.get("eps_cagr"), m.get("fcf_cagr")):
        if x is not None and x > 0:
            trend += 3.0 if x >= 0.15 else 2.0
    c["growth"] = round(g + min(trend, 6.0), 2)
    why["growth"] = (f"revenue CAGR {_pp(m.get('rev_cagr'))} ({m.get('rev_cagr_span') or 'N/A'}); "
                     f"EPS CAGR {_pp(m.get('eps_cagr'))}; FCF CAGR {_pp(m.get('fcf_cagr'))}")

    # Quality 20: return on capital 8, margin trend 4, leverage 4, FCF 4
    rc = m.get("roic_avg") if m.get("roic_avg") is not None else m.get("roe_avg")
    q = _lin(rc, 0.10, 0.40, 8)
    for ch in (m.get("gross_margin_change"), m.get("op_margin_change")):
        if ch is not None:
            q += 2.0 if ch >= 0 else (1.0 if ch >= -0.01 else 0.0)
    de = m.get("debt_to_equity")
    max_de = theme.get("max_de", 0.5)
    q += 2.0 if de is None or de <= 0 else _lin(max_de - de, 0, max_de, 2)
    cov = m.get("interest_coverage")
    q += 2.0 if cov is not None and cov >= 10 else (1.0 if cov is not None and cov >= 5 else 0.0)
    if m.get("fcf_years") and m.get("fcf_positive_years") == m.get("fcf_years"):
        q += 2.0
    if (m.get("fcf_cagr") or 0) > 0:
        q += 2.0
    c["quality"] = round(min(q, 20.0), 2)
    why["quality"] = (f"avg ROIC {_pp(m.get('roic_avg'))}, ROE {_pp(m.get('roe_avg'))}; "
                      f"op margin {_pp(m.get('op_margin'))} (Δ {_pp(m.get('op_margin_change'))}); "
                      f"D/E {'N/A' if de is None else f'{de:.2f}'}")

    # Moat 15 (proxy): gross margin level 6, stability 4, ROIC persistence 5
    mo = _lin(m.get("gross_margin"), 0.25, 0.70, 6)
    std = m.get("gross_margin_std")
    mo += 4.0 if std is not None and std <= 0.02 else (2.0 if std is not None and std <= 0.05 else 0.0)
    rmin = m.get("roic_min")
    mo += 5.0 if rmin is not None and rmin >= 0.15 else (3.0 if rmin is not None and rmin >= 0.10 else
                                                         (1.0 if rmin is not None and rmin >= 0.05 else 0.0))
    c["moat"] = round(mo, 2)
    why["moat"] = (f"proxy: gross margin {_pp(m.get('gross_margin'))}, "
                   f"lowest yearly ROIC {_pp(rmin)}")

    # Management / governance 10 (proxy): insiders 4, ISS risk 4, dilution 2
    ins = m.get("insider_pct")
    mg = 4.0 if ins is not None and ins >= 0.05 else (2.0 if ins is not None and ins >= 0.01 else 1.0)
    risk = m.get("governance_risk")
    if risk is None:
        mg += 2.0
    else:
        mg += 4.0 if risk <= 3 else (2.0 if risk <= 7 else 0.0)
        if risk >= 8:
            flags.append(f"high ISS governance risk ({risk}/10)")
    sc = m.get("share_change_annual")
    mg += 2.0 if sc is not None and sc <= 0 else (1.0 if sc is not None and sc <= 0.02 else 0.0)
    if sc is not None and sc > 0.04:
        flags.append(f"share count rising {_pp(sc)}/yr (dilution)")
    c["management"] = round(mg, 2)
    why["management"] = (f"proxy: insiders {_pp(ins)}, ISS risk {risk if risk is not None else 'N/A'}/10, "
                         f"shares {_pp(sc)}/yr")

    # Valuation 10: PEG 5, EV/EBITDA vs theme peers 5
    peg = m.get("peg")
    if peg is None or peg <= 0:
        v = 2.0
    else:
        v = 5.0 if peg <= 1 else 4.0 if peg <= 1.5 else 3.0 if peg <= 2 else 1.5 if peg <= 3 else 0.0
    ev = m.get("ev_ebitda")
    rel = (ev / peer_ev_ebitda) if ev and ev > 0 and peer_ev_ebitda else None
    if rel is None:
        v += 2.0
    else:
        v += 5.0 if rel <= 0.8 else 4.0 if rel <= 1.0 else 2.5 if rel <= 1.3 else 1.0 if rel <= 2 else 0.0
    c["valuation"] = round(v, 2)
    why["valuation"] = (f"P/E {'N/A' if m.get('pe') is None else round(m['pe'], 1)}, "
                        f"PEG {'N/A' if peg is None else round(peg, 2)}, EV/EBITDA "
                        f"{'N/A' if ev is None else round(ev, 1)} vs theme median "
                        f"{'N/A' if not peer_ev_ebitda else round(peer_ev_ebitda, 1)}")
    pe = m.get("pe")
    if (pe and pe > 60) or (peg and peg > 3) or (rel and rel > 2):
        flags.append("priced for perfection (P/E > 60, PEG > 3 or EV/EBITDA > 2× peers)")

    if m.get("rev_cagr_5y") is None:
        flags.append("5-yr revenue CAGR N/A – unverified")

    return {"total": round(sum(c.values()), 2), "components": c, "notes": why, "flags": flags}


def cap_bucket(market_cap: Optional[float]) -> str:
    if not market_cap:
        return "unknown"
    return "large" if market_cap >= LARGE_CAP else "mid" if market_cap >= MID_CAP else "small"
