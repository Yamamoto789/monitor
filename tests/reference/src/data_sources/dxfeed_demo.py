"""Local integration test against dxFeed's delayed demo service, never a public feed."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import Request

from data_sources import occ, spx_chain
from data_sources.http_client import urlopen
from data_sources.option_contracts import finite
from data_sources.spx_chain import ChainError

URL = "https://demo.dxfeed.com/webservice/rest/events.json"
BATCH = 4000  # under 100 kB per POST, sequential requests only


def symbol(code: str) -> str:
    """OCC strike is an integer in thousandths. Preserve fractional strikes exactly."""
    dollars, fraction = divmod(int(code[-8:]), 1000)
    return f".{code[:-8]}{dollars}.{fraction:03d}".rstrip("0").rstrip(".")


def quotes(symbols: list[str]) -> dict:
    body = urlencode(dict(events="Quote", symbols=",".join(symbols), timeout=5)).encode()
    request = Request(URL, data=body, headers={"User-Agent": "Macro-Monitor/1.0 (integration test)"})
    with urlopen(request, timeout=25) as response:
        payload = json.load(response)
    return checked_quotes(payload, symbols)


def checked_quotes(payload: dict, symbols: list[str]) -> dict:
    events = payload.get("Quote")
    if payload.get("status") not in ("OK", "TIMED_OUT") or not isinstance(events, dict) or not events:
        raise ChainError("dxFeed 無有效回應")
    if events.keys() - set(symbols):
        raise ChainError("dxFeed 回傳未請求的合約")
    return events


def _price(value: object, stamp: object, now_ms: int) -> tuple[float | None, int | None]:
    if type(stamp) is int and stamp > now_ms + 5000:
        raise ChainError("dxFeed 報價時間超前")
    if not finite(value) or value < 0 or type(stamp) is not int or stamp <= 0:
        return None, None
    return value, stamp


def fetch_chain(*, strict: bool = False) -> dict:
    report = occ.fetch_series()
    reference = spx_chain.inventory(report, datetime.now(timezone.utc))
    return price_chain(reference, quotes, strict=strict, source="dxfeed-demo")


def price_chain(reference: dict, fetch: Callable[[list[str]], dict], *, strict: bool, source: str) -> dict:
    """Price a copy so repeated snapshots never mutate the cached OCC inventory."""
    rows = [row.copy() for row in reference["data"]["options"]]
    mapped = {symbol(r["option"]): r for r in rows}
    names = list(mapped)
    if not names or len(names) != len(rows):
        raise ChainError("OCC 合約代碼有重複或缺失")
    latest = 0
    received = priced = valid = 0
    sides = set()
    for start in range(0, len(names), BATCH):
        batch = names[start : start + BATCH]
        events = fetch(batch)
        missing = [name for name in batch if name not in events]
        if missing:
            events.update(fetch(missing))
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        for name in batch:
            row = mapped[name]
            event = events.get(name, {})
            if event:
                if event.get("eventSymbol") != name:
                    raise ChainError("dxFeed 報價與合約代碼不符")
                received += 1
            bid, bt = _price(event.get("bidPrice"), event.get("bidTime"), now_ms)
            ask, at = _price(event.get("askPrice"), event.get("askTime"), now_ms)
            if bid is not None and ask is not None and bid > ask:
                bid = ask = bt = at = None
            if bid is not None and ask is not None and ask > 0:
                priced += 1
                if bid > 0:
                    valid += 1
                    code = row["option"]
                    sides.add((code[:-15], code[-9]))
            row.update(bid=bid, ask=ask, bid_time=bt, ask_time=at)
            latest = max(latest, bt or 0, at or 0)
    if sides != {(root, right) for root in occ.ROOTS for right in "CP"}:
        raise ChainError("缺少 SPX 或 SPXW 有效 Call／Put 報價")
    if strict and priced != len(rows):
        raise ChainError(f"僅 {priced}/{len(rows)} 份合約具備買賣價，保留原檔")
    return {
        "source": source,
        "timestamp": datetime.fromtimestamp(latest / 1000, timezone.utc).isoformat(),
        "occ_received_at": reference["timestamp"],
        "received_at": datetime.now(timezone.utc).isoformat(),
        "coverage": {"requested": len(rows), "received": received, "priced": priced, "valid": valid},
        "data": {"symbol": "SPX", "options": rows},
    }
