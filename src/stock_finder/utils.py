from __future__ import annotations


def normalize_ticker(ticker: str) -> str:
    return ticker.strip().upper()


def format_percent(value: float, precision: int = 1) -> str:
    return f"{value:+.{precision}f}%"
