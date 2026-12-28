"""Validate symbol/data-source combinations before making network requests."""

from __future__ import annotations

import re


SUPPORTED_SOURCES = {"ibkr", "marketdata", "cboe", "deribit", "okx", "taifex", "hkex", "futu", "sina", "demo"}
CRYPTO_OPTION_SYMBOLS = {"BTC", "ETH"}


def recommended_source(symbol: str) -> str:
    normalized = symbol.strip().upper()
    if normalized.endswith("-DEMO"):
        return "demo"
    if normalized in CRYPTO_OPTION_SYMBOLS:
        return "deribit"
    if normalized.startswith("TXO"):
        return "taifex"
    if normalized.startswith("HSI"):
        return "hkex"
    from data_sources.futu_hk import is_hk_stock_symbol
    if is_hk_stock_symbol(normalized):
        return "futu"
    if re.fullmatch(r"\d{6}", normalized):
        return "sina"
    return "cboe"


def validate_source_symbol(symbol: str, source: str) -> tuple[str, str]:
    normalized_symbol = symbol.strip().upper()
    normalized_source = source.strip().lower()
    if not normalized_symbol:
        raise ValueError("代碼不可為空")
    if normalized_source not in SUPPORTED_SOURCES:
        raise ValueError(f"未支援的資料源: {source}")
    if normalized_source in {"deribit", "okx"} and normalized_symbol not in CRYPTO_OPTION_SYMBOLS:
        suggestion = recommended_source(normalized_symbol)
        raise ValueError(
            f"{normalized_source.upper()} 只支援 BTC/ETH 期權，不能查詢 {normalized_symbol}；"
            f"請改用 {suggestion.upper()}"
        )
    if normalized_source == "hkex" and not normalized_symbol.startswith("HSI"):
        raise ValueError("HKEX adapter 目前只支援 HSI；其他代碼請選擇對應市場資料源")
    from data_sources.futu_hk import canonical_symbol, is_hk_stock_symbol
    if normalized_source == "futu":
        if not is_hk_stock_symbol(normalized_symbol):
            raise ValueError("Futu adapter 目前支援港股個股期權，例如 9988.HK 或 HK.09988")
        normalized_symbol = canonical_symbol(normalized_symbol)
    elif is_hk_stock_symbol(normalized_symbol) and normalized_source in {"cboe", "ibkr", "marketdata"}:
        raise ValueError(f"{normalized_symbol} 是港股代碼；港股個股期權請改用 FUTU 資料源")
    if normalized_source == "sina" and not re.fullmatch(r"\d{6}", normalized_symbol):
        raise ValueError("Sina adapter 只支援六位數中國 ETF 代碼，例如 510300")
    return normalized_symbol, normalized_source
