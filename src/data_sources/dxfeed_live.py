"""Opt-in dxFeed REST snapshots. No demo fallback, redirects or credential forwarding."""

from __future__ import annotations

import json
import re
from datetime import datetime, time, timezone
from http.client import HTTPSConnection
from urllib.parse import urlencode

from data_sources import dxfeed_demo, occ, spx_chain
from data_sources.http_client import ssl_context
from data_sources.option_contracts import finite
from data_sources.spx_chain import ChainError, NY
from market_calendar import calendar_override, is_us_session, last_completed_us_session

MAX_AGE_MS = 60_000


class LiveFeed:
    def __init__(self, host: str, token: str):
        if (
            not re.fullmatch(r"(?:[a-z0-9-]+\.)+dxfeed\.com", host)
            or host in ("demo.dxfeed.com", "tools.dxfeed.com")
            or not re.fullmatch(r"[!-~]+", token)
        ):
            raise ChainError("需要正式 DXFEED_HOST 和 DXFEED_TOKEN，不能使用測試站")
        self.host = host
        self._token = token
        self.reference: dict | None = None

    def _events(self, names: list[str], types: str) -> dict:
        body = urlencode(dict(events=types, symbols=",".join(names), timeout=5))
        connection = HTTPSConnection(self.host, timeout=15, context=ssl_context())
        try:
            connection.request(
                "POST",
                "/webservice/rest/events.json",
                body,
                {
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Authorization": "Bearer " + self._token,
                },
            )
            response = connection.getresponse()
            if response.status != 200:
                raise ChainError(f"dxFeed REST HTTP {response.status}，請確認端點與權限")
            payload = json.load(response)
        finally:
            connection.close()
        if payload.get("status") not in ("OK", "TIMED_OUT"):
            raise ChainError("dxFeed 無有效回應")
        return payload

    def _quotes(self, names: list[str]) -> dict:
        return dxfeed_demo.checked_quotes(self._events(names, "Quote"), names)

    def snapshot(self) -> dict:
        now = datetime.now(timezone.utc)
        local = now.astimezone(NY)
        close = time.fromisoformat(calendar_override("US_EQUITY", local.date())["close"] or "16:00")
        if not is_us_session(local.date()) or not time(9, 30) <= local.time() < close:
            raise ChainError("美股正常交易時段以外，暫停抓取")
        loaded = datetime.fromisoformat(self.reference["timestamp"]) if self.reference else None
        if (
            loaded is None
            or not 0 <= (now - loaded).total_seconds() < 900
            or loaded.astimezone(NY).date() != now.astimezone(NY).date()
        ):
            self.reference = spx_chain.inventory(occ.fetch_series(), now)
        assert self.reference is not None
        result = dxfeed_demo.price_chain(self.reference, self._quotes, strict=True, source="licensed-spx-v1")
        payload = self._events(["SPX", "VIX"], "Trade,Summary")
        received = datetime.now(timezone.utc)
        result["indices"] = validate(result, payload, received)
        result["received_at"] = received.isoformat()
        return result


def validate(chain: dict, payload: dict, now: datetime) -> dict:
    """Require recent two-sided evidence in both roots, plus the two cash indices."""
    ms = int(now.timestamp() * 1000)
    latest = int(round(datetime.fromisoformat(chain["timestamp"]).timestamp() * 1000))
    recent = {
        (r["option"][:-15], r["option"][-9])
        for r in chain["data"]["options"]
        if r["bid"] > 0 and ms - min(r["bid_time"], r["ask_time"]) <= MAX_AGE_MS
    }
    if not 0 <= ms - latest <= MAX_AGE_MS or recent != {(root, side) for root in occ.ROOTS for side in "CP"}:
        raise ChainError("SPX／SPXW 缺少 60 秒內的雙向 Call／Put 報價")
    epoch = datetime(1970, 1, 1).date()
    day = (now.astimezone(NY).date() - epoch).days
    previous = (last_completed_us_session(now) - epoch).days
    indices: dict = {"Trade": {}, "Summary": {}}
    for name in ("SPX", "VIX"):
        t = payload.get("Trade", {}).get(name, {})
        ref = payload.get("Summary", {}).get(name, {})
        if (
            t.get("eventSymbol") != name
            or ref.get("eventSymbol") != name
            or t.get("extendedTradingHours")
            or t.get("dayId") != day
            or ref.get("dayId") != day
            or ref.get("prevDayId") != previous
            or type(t.get("time")) is not int
            or not 0 <= ms - t["time"] <= MAX_AGE_MS
            or not all(finite(x) and x > 0 for x in (t.get("price"), ref.get("prevDayClosePrice")))
        ):
            raise ChainError(f"{name} 超過 60 秒或交易日與前收資料不符")
        indices["Trade"][name] = {k: t[k] for k in ("eventSymbol", "dayId", "price", "time")}
        indices["Summary"][name] = {
            k: ref[k] for k in ("eventSymbol", "dayId", "prevDayId", "prevDayClosePrice")
        }
    return indices
