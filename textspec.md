# yfinance Day Trading Opportunity Finder — Solution Document
Version: 0.1 | Date: 2026-05-15

## 1. Problem Statement
A trader holds a watchlist (basket) of ticker symbols. Each morning before market open — or during pre-market — they need to quickly identify which 1–3 tickers from that basket present the strongest intraday trading opportunity for that session. Currently this requires manually checking multiple tools (charting software, news feeds, screeners) across every ticker, which is slow and inconsistent.

The goal is a utility that automates this scan, applies consistent criteria, and surfaces a short ranked list of opportunities with supporting evidence.

## 2. Scope
In scope:

- Scanning a user-defined basket of ticker symbols (equities, ETFs)
- Evaluating each ticker across three signal categories: volume, technicals, and news/catalysts
- Producing a ranked shortlist with a brief rationale per ticker
- Supporting both pre-market and intraday scan modes

Out of scope (for v1):

- Automated order execution
- Options flow analysis
- Multi-day swing trade signals
- Portfolio risk management

## 3. Users & Use Cases
### Primary User
A retail or semi-professional day trader who manages their own watchlist and makes discretionary trade decisions.

### Core Use Cases
| # | Use Case | Trigger |
|---|---|---|
| UC-1 | Morning pre-market scan | Run manually ~30 min before open |
| UC-2 | Intraday re-scan | Run manually at any point during session |
| UC-3 | Add/remove tickers from basket | Configuration update, not a scan |
| UC-4 | Review rationale for a flagged ticker | After scan, drill into one ticker |

## 4. Signal Categories & Parameters
Each ticker is evaluated across three independent signal categories. Signals are inputs to a scoring model; no single signal is decisive on its own.

### 4.1 Volume Signals
| Signal | What it measures | Why it matters for day trading |
|---|---|---|
| Relative volume (RVOL) | Today's volume so far vs. average volume for the same time of day over N trailing days | High RVOL (> 1.5×) indicates unusual participation — required for liquidity and follow-through |
| Pre-market volume | Share volume traded in pre-market session | A proxy for overnight catalyst reaction; high pre-market volume often sets the intraday range |
| Volume trend intraday | Is volume accelerating or decelerating in the current candle sequence | Confirms or warns against a developing move |

### 4.2 Technical Signals
| Signal | What it measures | Why it matters |
|---|---|---|
| Gap % at open | % difference between prior close and today's open | Gapping stocks attract momentum traders and set clear levels |
| Price vs. key moving averages (9 EMA, 20 EMA, VWAP) | Relative position of price to these levels | Defines bias (long above / short below) and support/resistance |
| ATR (Average True Range) | Average daily range over N days | Determines if the stock moves enough to be worth trading intraday |
| RSI (14-period) | Momentum oscillator | Identifies overextended conditions; extremes can signal reversal setups |
| Price near key level | Distance from recent high/low, round number, or prior day close | Breakouts and reversals cluster around these levels |
| Trend alignment | Is the short-term trend (today) aligned with the medium-term trend (5-day)? | Trades with trend have higher win probability |

### 4.3 News / Catalyst Signals
| Signal | What it measures | Why it matters |
|---|---|---|
| Earnings event | Is there an earnings release today or within 1 day? | Earnings cause large moves; also increases risk |
| News headline count | Number of news items in last 12–24 hours | Volume of coverage correlates with retail attention |
| Headline sentiment | Rough directional tone of headlines (positive / negative / neutral) | Contextualizes whether volume is buy-driven or sell-driven |
| SEC filing flag | 8-K, S-1, or other material filing today | Regulatory filings are hard catalysts |
| Analyst action | Upgrade, downgrade, or price target change today | Can define the session's directional bias |

## 5. Scoring Model (Conceptual)
Each ticker receives a composite opportunity score used only for ranking within the basket. The score is not a buy/sell signal — it is a prioritization tool.

Score Components

```
Opportunity Score = (Volume Score × W_vol) + (Technical Score × W_tech) + (Catalyst Score × W_cat)
```

Where `W_vol + W_tech + W_cat = 1.0`. Default weights are a starting point and should be user-tunable.

### Thresholds & Filters (Gates)
Before scoring, tickers must pass minimum gates or they are excluded from the shortlist entirely:

| Gate | Default threshold | Rationale |
|---|---|---|
| RVOL | ≥ 1.5× | No volume = no liquidity = no setup |
| ATR | ≥ $0.50 (or 1.5% of price) | Stock must move enough to trade |
| Average daily volume | ≥ 500K shares | Minimum liquidity floor |
| Price | ≥ $5.00 | Avoids highly speculative sub-penny dynamics |

Tickers that do not clear all gates are shown as "No Setup" rather than ranked, so the trader knows they were evaluated and dismissed.

### Output Ranking
The utility outputs:

- Top picks (1–3 tickers that cleared gates and ranked highest)
- Watchlist (tickers that cleared gates but ranked lower — worth monitoring)
- No Setup (tickers that failed one or more gates)

## 6. Output Structure
Each output entry contains:

```
TICKER   Score: 82/100   Bias: LONG
──────────────────────────────────────────────────
Gap:       +4.2%   above prior day high
RVOL:      2.8×    (pre-market + first 30 min)
vs VWAP:   above
vs 9 EMA:  above
RSI:       61 — momentum, not overextended
ATR:       $1.80   (sufficient range)
Catalyst:  Analyst upgrade — BofA raised to Buy, PT $48
News:      3 headlines in last 12h — mixed sentiment
Why it ranks: Strong gap with catalyst, high relative volume,
clean technical structure above VWAP and 9 EMA.
Risk level: Medium (gap can fill if market reverses)
```

The rationale paragraph is human-readable and explains the confluence of signals, not just lists the numbers.

## 7. Data Requirements
| Data Type | Frequency needed | Source category |
|---|---|---|
| OHLCV historical (60–90 days) | Once per session | Market data API |
| Intraday OHLCV (1-min, 5-min) | Real-time or 15-min delayed | Market data API |
| Pre-market price & volume | Pre-market window | Market data API |
| Earnings calendar | Daily | Financial data API |
| News headlines + timestamps | Last 24 hours | News API |
| SEC filings (8-K, S-1) | Daily | SEC EDGAR or financial API |
| Analyst actions | Daily | Financial data API |

## 8. Operational Modes
### Mode 1 — Pre-Market Scan (recommended primary mode)
- Run 30–60 minutes before market open
- Uses prior-day close, pre-market price/volume, overnight news, and calendar events
- Produces the morning shortlist before the bell

### Mode 2 — Intraday Scan
- Run at any point during the session (e.g., 9:45 AM, 10:30 AM)
- Incorporates live or delayed intraday price/volume data
- Re-ranks the basket as conditions evolve
- Useful for identifying setups that emerge after open (late gappers, breakouts)

### Mode 3 — Basket Update (no scan)
- Add or remove tickers from the basket
- Adjust weighting parameters and gates
- No market data consumed

## 9. Key Constraints & Assumptions
- Discretionary, not automated: The output informs the trader's decision; it does not execute trades or set alerts autonomously (v1).
- Not financial advice: The utility scores opportunity, not certainty. All trades require human judgment.
- Scan latency tolerance: Pre-market scans can tolerate 1–5 min latency. Intraday re-scans ideally < 30 sec end-to-end.
- Basket size: Designed for 10–50 tickers. Larger baskets increase API cost and scan time.
- Market hours: US equities focus. Pre-market window 4:00–9:30 AM ET; regular session 9:30 AM–4:00 PM ET.

## 10. Open Questions (to resolve before implementation)
| # | Question | Impact |
|---|---|---|
| OQ-1 | Should news sentiment be AI-derived (LLM) or rule-based (keyword matching)? | Accuracy vs. cost/latency |
| OQ-2 | How should the utility handle earnings-day tickers — higher risk flag or exclusion? | Affects gate logic |
| OQ-3 | Should weights be fixed or ML-tuned over time against past setups? | Scope and complexity |
| OQ-4 | Should the basket support groups/sectors (e.g., "tech basket" vs "biotech basket")? | Configuration design |
| OQ-5 | What is the acceptable staleness for "real-time" data — 0-min, 15-min delayed? | API tier selection |
| OQ-6 | Should each scan session be persisted so the trader can review historical scans? | Storage requirement |

This document is the blueprint — once you sign off on the open questions and any adjustments to the signal set or scoring model, it becomes the spec to build against.

---

## Data Source Recommendation
For the first implementation, the best free stack is:

- `yfinance` for historical OHLCV and basic pre-market/after-hours prices
- `Alpaca` free tier for real-time intraday price/volume data
- SEC EDGAR REST API for filings

For production v1, a paid stack that covers the spec cleanly is:

- `Polygon.io Starter` for real-time prices, volume, news, and history
- `Benzinga Pro API` for headlines, analyst actions, and earnings / SEC catalyst data

Note: Technical indicators like VWAP, EMA, RSI, and ATR can be calculated from raw OHLCV data and do not require a separate paid provider.
