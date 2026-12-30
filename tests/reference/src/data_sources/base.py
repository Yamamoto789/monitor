"""Common provider contract for option-chain adapters."""

from __future__ import annotations

from typing import Protocol


class OptionChainProvider(Protocol):
    """Adapters return the provider-neutral raw schema consumed by normalize.py."""

    def fetch_and_convert(self, symbol: str) -> dict:
        ...


REQUIRED_STANDARD_FIELDS = {
    "symbol", "market", "underlying_price", "timestamp", "options",
}


def validate_standard_snapshot(snapshot: dict) -> dict:
    missing = sorted(REQUIRED_STANDARD_FIELDS - snapshot.keys())
    if missing:
        raise ValueError(f"provider snapshot missing fields: {', '.join(missing)}")
    if not isinstance(snapshot.get("options"), list):
        raise ValueError("provider snapshot options must be a list")
    return snapshot
