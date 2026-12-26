# Research

## Validated backtests (2017–2026, point-in-time data)

```bash
.venv/bin/python -m research.weekly_rules_backtest   # Weekly Picks rules; report uploads to the Backtests page
```

These use `research/history.py`: official Alpaca daily bars (split/dividend adjusted,
**including delisted and acquired companies**), S&P 500 membership **as of each month**
(rebuilt from the Wikipedia page's revision history), and Cboe's VIX history. Every
report states its price coverage of point-in-time members and its limits.

`research/backtest_core.py` adds trading costs (slippage + half-spread per side),
walk-forward testing (tune on 3 years, test on the next unseen year), and the
overfitting checks: probabilistic and **deflated Sharpe ratio**. The DSR counts every
parameter set ever evaluated, from **`research/trials.jsonl`**: it is committed, and
lines must never be removed, or the correction for variants tried stops being honest.
Reports are saved in `research/reports/` and uploaded with `WEEKLY_IMPORT_TOKEN`.

A strategy "passes" only when its walk-forward Sharpe beats SPY over the same weeks,
its DSR is at least 0.95, and its live settings beat SPY and 90% of random picks.

## Earlier studies (short history, current membership)

Backtests and studies behind Daily Picks and the removed AutoPilot. Run them from the repo
root with the project virtualenv:

```bash
.venv/bin/python -m research.selection_backtest      # Daily Picks selection methods
.venv/bin/python -m research.orb_stocks_in_play      # ORB "Stocks in Play" (Zarattini et al. 2024)
```

Data comes from yfinance (free): **5-minute bars only go back ~60 days**, so every
study covers roughly the last two to three months. Downloads are cached in
`research/.cache/` (git-ignored) per day. The broad universe is the S&P 1500
(`api/data/sp1500.txt`; refresh with `research.data.refresh_sp1500()`, which needs
`pip install -e '.[research]'`). It uses *current* index membership, so there is
some survivorship bias.

`selection_backtest` also reads historical Benzinga news through Alpaca when
`ALPACA_API_KEY` / `ALPACA_API_SECRET` are set (`--no-news` skips it).

## Shared code, not copies

The selection backtest calls the same functions the live app uses —
`api.daily_picks.evaluate_symbol`, `rank`, `setup_state` and `api.universe.prefilter` —
so a change to the live rules is automatically what gets tested.

## Findings so far (2026-11-11)

| Study | Result |
|---|---|
| AutoPilot entry signal (1,399 trades, 18 stocks) | ~0R per trade under every exit rule: the entry has no edge |
| ORB "Stocks in Play", S&P 1500, 1-min bars | Negative: −0.32R to −0.90R before slippage with the paper's stop; ~−0.05R with wider stops |
| VWAP trend (QQQ/SPY), first-hour momentum, SPY filter | No edge after costs |
| Noise-area momentum (SPY/QQQ) | Positive but only 45 days: inconclusive |
| **Daily Picks selection** (44 days, 1,519 stocks) | See below |

### Daily Picks selection backtest

Picks are made at 10:00 ET from data available then; five picks a day per method.

| Method | Range after 10:00 (×ATR) | Continuation (×ATR) |
|---|---|---|
| Rebuilt movers (new) | **1.35** | +0.09 (t=1.5) |
| Movers + Benzinga catalyst | 1.28 | +0.07 (t=1.2) |
| Fixed list, new pipeline | 0.83 | −0.07 (t=−2.0) |
| Fixed list, old scoring | 0.73 | −0.05 |
| Random liquid stocks | 0.79 | +0.01 |

- **Discovery works:** movers move ~70% more after 10:00 than random liquid stocks
  (t=10) and much more than the fixed list, whose names tend to fade.
- **No trade rule makes money on any selection:** with a 0.25×ATR stop and 2R
  target, every method/rule combination is between −0.20R and +0.08R per trade,
  none significant. The tight stop gets whipsawed most on the movers — the
  stocks that move the most.
- **Setup detection describes the chart; it isn't an edge.** The first version
  fired on ~100% of picks by noon. The stricter v2 rules (bounded VWAP zone,
  reclaim margin, rejection candle, volume confirmation, most-recent ORB
  re-break) fire on 48–63% of picks — selective now — but still return −0.04R to
  −0.23R per trade (none significant). The app labels these states
  `setup_detected` / `forming` / `extended` / `no_setup`, not "actionable".
- **Benzinga catalysts** slightly improved movers (−0.03R vs −0.18R at market entry)
  but not significantly.

AutoPilot, which traded these plans, was removed on 2026-12-26.

Next questions worth testing (decide the rules *before* looking at results):
wider stops / hold-to-close on movers in the direction of the day's move, and a
stricter setup definition.
