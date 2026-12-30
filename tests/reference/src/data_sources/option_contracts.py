"""Shared OCC symbology and quality rules for US option-chain adapters."""

import math
import re
from datetime import date
from typing import TypeGuard

# OCC 標準期權代碼格式，例如 "AAPL260701C00225000"：
# 根代碼(可變長度) + 到期日YYMMDD(6碼) + C/P(1碼) + 履約價*1000(8碼)
# 這是美股期權業界通用的命名慣例，不是 Cboe 私有格式
_OCC_SYMBOL_RE = re.compile(r"^(?P<root>[A-Z]+)(?P<date>\d{6})(?P<type>[CP])(?P<strike>\d{8})$")


def parse_occ_symbol(occ_symbol: str) -> dict:
    """解析 OCC 標準期權代碼，回傳 {root, expiration, type, strike}"""
    match = _OCC_SYMBOL_RE.match(occ_symbol)
    if not match:
        raise ValueError(f"無法解析的 OCC 期權代碼: {occ_symbol}")

    date_str = match.group("date")
    expiration = f"20{date_str[0:2]}-{date_str[2:4]}-{date_str[4:6]}"
    option_type = "call" if match.group("type") == "C" else "put"
    strike = int(match.group("strike")) / 1000.0

    date.fromisoformat(expiration)
    if strike <= 0:
        raise ValueError("Invalid option strike")
    return {"root": match.group("root"), "expiration": expiration, "type": option_type, "strike": strike}


def finite(value: object) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def valid_quote(
    bid: float | None, ask: float | None, iv: float | None, volume: int | None, oi: int | None
) -> bool:
    if bid is None or ask is None or iv is None or volume is None or oi is None:
        return False
    return all(finite(v) for v in (bid, ask, iv, volume, oi)) and (
        0 < bid <= ask and iv > 0 and volume >= 0 and oi >= 0 and int(oi) == oi and int(volume) == volume
    )


def valid_chain(payload: dict) -> bool:
    rows = payload.get("options")
    spot = payload.get("underlying_price")
    if not isinstance(rows, list) or not finite(spot) or spot <= 0:
        return False
    sides = set()
    for row in rows:
        if not isinstance(row, dict) or not valid_quote(
            row.get("bid"), row.get("ask"), row.get("iv"), row.get("volume"), row.get("open_interest")
        ):
            return False
        if not finite(row.get("strike")) or row["strike"] <= 0:
            return False
        sides.add(row.get("type"))
    return sides == {"call", "put"}
