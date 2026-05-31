"""Entry point: python -m stock_finder  or  stock-finder CLI."""
from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import sys

from .config import ScanConfig, ScanMode
from .providers import YFinanceMarketProvider, YFinanceNewsProvider
from .scanner import Scanner


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="stock-finder",
        description="Day trading opportunity scanner for a user-defined basket of tickers.",
    )
    parser.add_argument(
        "tickers",
        nargs="+",
        metavar="TICKER",
        help="Ticker symbols to scan (e.g. AAPL TSLA NVDA)",
    )
    parser.add_argument(
        "--mode",
        choices=["pre_market", "intraday"],
        default="pre_market",
        help="Scan mode (default: pre_market)",
    )
    parser.add_argument("--top", type=int, default=3, metavar="N", help="Max top picks (default: 3)")
    parser.add_argument("--limit", type=int, default=10, metavar="N", help="Total output limit (default: 10)")
    parser.add_argument("--no-news", dest="news", action="store_false", help="Skip news/catalyst fetch")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output raw JSON")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )

    config = ScanConfig(
        basket=args.tickers,
        mode=ScanMode(args.mode),
        max_top_picks=args.top,
        output_limit=args.limit,
        include_news=args.news,
        include_filings=args.news,
        include_analyst_actions=args.news,
    )

    scanner = Scanner(
        market_provider=YFinanceMarketProvider(),
        news_provider=YFinanceNewsProvider(),
    )

    result = scanner.run(config)

    if args.as_json:
        print(_to_json(result))
    else:
        _print_result(result)


def _to_json(result) -> str:
    def _default(obj):
        if hasattr(obj, "value"):
            return obj.value
        return str(obj)

    return json.dumps(dataclasses.asdict(result), indent=2, default=_default)


def _print_result(result) -> None:
    print(f"\nScan {result.timestamp}  |  mode: {result.config.mode.value}")
    print("=" * 60)

    if result.top_picks:
        print("\nTOP PICKS")
        for o in result.top_picks:
            _print_outcome(o)

    if result.watchlist:
        print("\nWATCHLIST")
        for o in result.watchlist:
            _print_outcome(o)

    if result.no_setup:
        print("\nNO SETUP")
        for o in result.no_setup:
            reasons = "; ".join(o.gate_fail_reasons) if o.gate_fail_reasons else "—"
            print(f"  {o.ticker:<8s}  {reasons}")

    print()


def _print_outcome(o) -> None:
    price = f"${o.signals.last_price:.2f}" if o.signals.last_price is not None else "n/a"
    rvol = f"{o.signals.rvol:.1f}x" if o.signals.rvol is not None else "n/a"
    rsi = f"{o.signals.rsi:.0f}" if o.signals.rsi is not None else "n/a"
    gap = f"{o.signals.gap_pct:+.1f}%" if o.signals.gap_pct is not None else "n/a"
    atr = f"${o.signals.atr:.2f}" if o.signals.atr is not None else "n/a"

    print(f"\n  {o.ticker:<8s}  Score: {o.score:.0f}/100   Bias: {o.bias.value}   Price: {price}")
    print(f"  {'─' * 52}")
    print(f"  {'Gap:':<12s}{gap:<12s}{'RVOL:':<8s}{rvol}")
    print(f"  {'vs VWAP:':<12s}{o.signals.price_vs_vwap or 'n/a':<12s}{'RSI:':<8s}{rsi}")
    print(f"  {'vs 9 EMA:':<12s}{o.signals.price_vs_9ema or 'n/a':<12s}{'ATR:':<8s}{atr}")
    print(f"  {'vs 20 EMA:':<12s}{o.signals.price_vs_20ema or 'n/a'}")
    if o.rationale:
        print(f"  Rationale: {o.rationale}")

    p = o.position
    if p is None:
        return
    print(f"  {'─' * 52}")
    if p.take_position:
        stop_pct = (p.stop_loss - p.entry) / p.entry * 100
        tgt_pct = (p.target - p.entry) / p.entry * 100
        print(f"  POSITION: {p.direction}")
        print(f"  {'Entry:':<10s}${p.entry:.2f}")
        print(f"  {'Stop:':<10s}${p.stop_loss:.2f}  (−${p.risk_per_share:.2f} / {stop_pct:.1f}%)")
        print(f"  {'Target:':<10s}${p.target:.2f}  (+${p.reward_per_share:.2f} / +{tgt_pct:.1f}%)")
        print(f"  {'R:R:':<10s}{p.risk_reward_ratio:.1f}:1")
    else:
        print(f"  NO POSITION — {p.skip_reason}")


if __name__ == "__main__":
    main()
