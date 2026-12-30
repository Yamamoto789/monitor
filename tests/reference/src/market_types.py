"""Normalized daily market data shared by providers and analytics."""

from typing import TypedDict


class DailyBar(TypedDict):
    date: str
    symbol: str
    source: str
    open: float
    high: float
    low: float
    close: float
    volume: float
