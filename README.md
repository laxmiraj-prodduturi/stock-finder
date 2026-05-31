# Stock Finder

A day trading opportunity scanner for a user-defined watchlist. Given a basket of ticker symbols, it evaluates each one across volume, technical, and catalyst signals, applies configurable gate filters, and returns a ranked shortlist with a plain-English rationale for each pick.

Supports both **pre-market** and **intraday** scan modes. Data is sourced from [yfinance](https://github.com/ranaroussi/yfinance) with no paid API required.

---

## Contents

- [Installation](#installation)
- [Quick start — CLI](#quick-start--cli)
- [CLI reference](#cli-reference)
- [Quick start — Python API](#quick-start--python-api)
- [How scoring works](#how-scoring-works)
- [Configuration reference](#configuration-reference)
- [Scan modes](#scan-modes)
- [Output format](#output-format)
- [Running tests](#running-tests)
- [Project layout](#project-layout)

---

## Installation

Requires Python 3.10+.

```bash
# Install from source (editable)
pip install -e .

# Install with dev/test dependencies
pip install -e ".[dev]"
```

Or install runtime dependencies only:

```bash
pip install -r requirements.txt
```

---

## Quick start — CLI

```bash
# Pre-market scan (default) — run ~30 min before market open
stock-finder AAPL TSLA NVDA MSFT SPY

# Intraday scan — run any time during the session
stock-finder AAPL TSLA NVDA --mode intraday

# Skip news/catalyst fetching (faster)
stock-finder AAPL TSLA --no-news

# Output as JSON
stock-finder AAPL TSLA NVDA --json

# Enable debug logging to see provider errors
stock-finder AAPL TSLA --verbose
```

You can also invoke it as a Python module without installing the entry point:

```bash
python -m stock_finder AAPL TSLA NVDA
```

---

## CLI reference

```
usage: stock-finder [-h] [--mode {pre_market,intraday}] [--top N] [--limit N]
                    [--no-news] [--json] [--verbose]
                    TICKER [TICKER ...]

positional arguments:
  TICKER                Ticker symbols to scan (e.g. AAPL TSLA NVDA)

options:
  --mode {pre_market,intraday}
                        Scan mode (default: pre_market)
  --top N               Maximum number of top picks to show (default: 3)
  --limit N             Total output limit across top picks + watchlist (default: 10)
  --no-news             Skip news, earnings, SEC filing, and analyst fetching
  --json                Output raw JSON instead of formatted text
  --verbose             Enable DEBUG logging (shows provider errors)
  -h, --help            Show this help message and exit
```

---

## Quick start — Python API

```python
from stock_finder import Scanner, ScanConfig, ScanMode
from stock_finder.providers import YFinanceMarketProvider, YFinanceNewsProvider

config = ScanConfig(
    basket=["AAPL", "TSLA", "NVDA", "SPY", "QQQ"],
    mode=ScanMode.PRE_MARKET,
    max_top_picks=3,
)

scanner = Scanner(
    market_provider=YFinanceMarketProvider(),
    news_provider=YFinanceNewsProvider(),
)

result = scanner.run(config)

for pick in result.top_picks:
    print(f"{pick.ticker}  score={pick.score}  bias={pick.bias.value}")
    print(f"  {pick.rationale}")

for ticker in result.no_setup:
    print(f"{ticker.ticker}  skipped: {'; '.join(ticker.gate_fail_reasons)}")
```

### Using the dummy news provider

If you want to scan without any news/catalyst fetching (faster, no external calls for news):

```python
from stock_finder.providers.news_dummy import DummyNewsProvider

scanner = Scanner(
    market_provider=YFinanceMarketProvider(),
    news_provider=DummyNewsProvider(),
)
```

Or pass `include_news=False` to `ScanConfig` to disable news fetching while keeping the real provider wired up:

```python
config = ScanConfig(basket=["AAPL", "TSLA"], include_news=False)
```

### Inspecting the full result

```python
result = scanner.run(config)

# Top-ranked tickers that cleared all gates
for pick in result.top_picks:
    s = pick.signals
    print(f"{pick.ticker}: score={pick.score}, rvol={s.rvol}, rsi={s.rsi:.0f}, gap={s.gap_pct:+.1f}%")

# Tickers that passed gates but ranked lower — worth monitoring
for pick in result.watchlist:
    print(f"{pick.ticker} (watchlist): {pick.rationale}")

# Tickers that failed one or more gate filters
for pick in result.no_setup:
    print(f"{pick.ticker}: {', '.join(pick.gate_fail_reasons)}")

print(f"Scanned at: {result.timestamp}")
```

---

## How scoring works

Each ticker receives a composite **opportunity score (0–100)** used only for ranking within the basket. The score is not a buy/sell signal.

```
Score = (Volume Score × W_vol) + (Technical Score × W_tech) + (Catalyst Score × W_cat)
```

| Component | Default weight | What drives it |
|---|---|---|
| Volume | 35% | Relative volume (RVOL) vs. 20-day average |
| Technical | 45% | Price position vs. VWAP, 9 EMA, 20 EMA |
| Catalyst | 20% | Earnings flag, news count, SEC filing, analyst action |

### Gate filters

Before scoring, every ticker must pass all four gates or it is placed in **No Setup** and excluded from ranking:

| Gate | Default | Rationale |
|---|---|---|
| RVOL | ≥ 1.5× | Minimum participation required for follow-through |
| ATR | ≥ $0.50 | Stock must move enough to be worth trading intraday |
| Avg daily volume | ≥ 500K shares | Minimum liquidity floor |
| Price | ≥ $5.00 | Avoids sub-penny dynamics |

All thresholds are configurable — see [Configuration reference](#configuration-reference).

---

## Configuration reference

`ScanConfig` controls all scanner behaviour:

```python
from stock_finder.config import ScanConfig, ScanMode, GateConfig, WeightConfig

config = ScanConfig(
    basket=["AAPL", "TSLA", "NVDA"],   # list of ticker symbols (case-insensitive)
    mode=ScanMode.PRE_MARKET,           # PRE_MARKET or INTRADAY
    gates=GateConfig(
        min_rvol=2.0,                   # require stronger participation
        min_atr=0.75,                   # require wider daily range
        min_volume=1_000_000,           # higher liquidity floor
        min_price=10.0,                 # exclude cheaper names
    ),
    weights=WeightConfig(
        volume=0.4,
        technical=0.4,
        catalyst=0.2,
    ),
    historical_days=90,                 # days of OHLCV history for ATR/avg volume
    intraday_interval="5m",             # yfinance interval for intraday data
    max_top_picks=3,                    # number of top-ranked picks to surface
    output_limit=10,                    # total entries shown (top picks + watchlist)
    include_news=True,                  # fetch news headlines and earnings events
    include_filings=True,               # fetch SEC filings flag
    include_analyst_actions=True,       # fetch analyst upgrades/downgrades
    timezone="US/Eastern",
)
```

Weights do not need to sum to 1.0 — they are normalized automatically on construction if they don't.

---

## Scan modes

| Mode | When to use | Behaviour |
|---|---|---|
| `ScanMode.PRE_MARKET` | ~30–60 min before market open | Uses prior-day close and pre-market price/volume snapshot; skips intraday fetch |
| `ScanMode.INTRADAY` | Any point during the session | Fetches live intraday OHLCV; computes VWAP, EMA, RSI, gap, and volume trend from session data |
| `ScanMode.BASKET_UPDATE` | Not a scan | Raises `ValueError` — update the basket config and re-run with a scan mode |

---

## Output format

### Formatted (default)

```
Scan 2026-05-15T13:45:00+00:00  |  mode: intraday
============================================================

TOP PICKS

  NVDA      Score: 84/100   Bias: LONG   Price: $875.20
  ────────────────────────────────────────────────────────
  Gap:        +3.1%       RVOL:   2.8x
  vs VWAP:    above       RSI:    63
  vs 9 EMA:   above       ATR:    $18.40
  vs 20 EMA:  above
  Rationale: gap +3.1%; RVOL 2.8x; above VWAP; above 9 EMA; above 20 EMA; 3 recent headlines.

  AAPL      Score: 61/100   Bias: LONG   Price: $192.40
  ────────────────────────────────────────────────────────
  Gap:        +0.8%       RVOL:   1.7x
  vs VWAP:    above       RSI:    55
  vs 9 EMA:   near        ATR:    $3.10
  vs 20 EMA:  above
  Rationale: gap +0.8%; RVOL 1.7x; above VWAP; near 9 EMA; above 20 EMA.

WATCHLIST
  TSLA      Score: 48/100   Bias: NEUTRAL   Price: $172.10
  ...

NO SETUP
  SPY       RVOL below threshold; ATR below threshold
  QQQ       RVOL below threshold
```

### JSON (`--json`)

```bash
stock-finder AAPL TSLA --json | python3 -m json.tool
```

Returns a full JSON object with `top_picks`, `watchlist`, `no_setup`, `timestamp`, and the full `config` and `signals` for each ticker.

---

## Running tests

```bash
# Run all tests
pytest

# With coverage report
pytest --cov=stock_finder --cov-report=term-missing

# Run a specific test class
pytest tests/test_scanner.py::TestCheckGates -v
```

---

## Project layout

```
stock-finder/
├── src/
│   └── stock_finder/
│       ├── __init__.py          # Public API: Scanner, ScanConfig, ScanMode, ScanResult
│       ├── __main__.py          # CLI entry point (python -m stock_finder)
│       ├── scanner.py           # Core Scanner class — signal population, scoring, gating
│       ├── config.py            # ScanConfig, GateConfig, WeightConfig, ScanMode
│       ├── model.py             # Data classes: ScanResult, TickerOutcome, SignalValues
│       ├── data_providers.py    # Abstract base classes for market and news providers
│       ├── utils.py             # normalize_ticker, format_percent
│       └── providers/
│           ├── yfinance_provider.py  # MarketDataProvider backed by yfinance
│           ├── news_yfinance.py      # NewsProvider backed by yfinance
│           └── news_dummy.py         # No-op NewsProvider for testing / no-news runs
├── tests/
│   ├── test_scanner.py          # Unit + integration tests for Scanner
│   └── test_config.py           # Tests for ScanConfig and WeightConfig
├── pyproject.toml
├── requirements.txt
└── textspec.md                  # Full product and signal specification
```
