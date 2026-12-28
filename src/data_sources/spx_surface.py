"""Public FlashAlpha SPX volatility grid. This feed contains no tradable quotes."""

from __future__ import annotations

import json
from bisect import bisect_right
from datetime import datetime, timezone
from urllib.request import Request
from zoneinfo import ZoneInfo

from data_sources.http_client import urlopen
from data_sources.option_contracts import finite
from market_calendar import is_us_session, last_completed_us_session

URL = "https://lab.flashalpha.com/v1/surface/SPX"
NY = ZoneInfo("America/New_York")


def fetch_surface() -> dict:
    request = Request(URL, headers={"User-Agent": "Macro-Monitor/1.0", "Accept": "application/json"})
    with urlopen(request, timeout=12) as response:
        payload = json.loads(response.read(1024 * 1024))
    if not isinstance(payload, dict):
        raise ValueError("Invalid SPX surface response")
    return payload


def _bracket(axis: list[float], x: float) -> tuple[int, float]:
    i = min(bisect_right(axis, x) - 1, len(axis) - 2)
    return i, (x - axis[i]) / (axis[i + 1] - axis[i])


class Surface:
    """IV is decimal, rows are years to expiry and columns are log-moneyness."""

    def __init__(self, data: dict, now: datetime) -> None:
        if data.get("symbol") != "SPX" or not finite(data.get("spot")) or data["spot"] <= 0:
            raise ValueError("Expected SPX surface with positive spot")
        self.spot = data["spot"]
        self.as_of = datetime.fromisoformat(str(data.get("as_of")).replace("Z", "+00:00"))
        if self.as_of.tzinfo is None or self.as_of > now:
            raise ValueError("Invalid SPX surface time")
        session = self.as_of.astimezone(NY).date()
        if not is_us_session(session) or session < last_completed_us_session(now):
            raise ValueError("SPX surface is stale or outside a trading day")
        self.as_of = self.as_of.astimezone(timezone.utc)
        n = data.get("grid_size")
        if type(n) is not int or not 2 <= n <= 512:
            raise ValueError("Invalid surface grid size")
        self.years: list[float] = data.get("tenors", [])
        self.log_strikes: list[float] = data.get("moneyness", [])
        self.grid: list[list[float]] = data.get("iv", [])
        for axis in (self.years, self.log_strikes):
            if (
                not isinstance(axis, list)
                or len(axis) != n
                or not all(map(finite, axis))
                or any(a >= b for a, b in zip(axis, axis[1:]))
            ):
                raise ValueError("Invalid surface axis")
        if self.years[0] <= 0 or not isinstance(self.grid, list) or len(self.grid) != n:
            raise ValueError("Invalid surface tenors or IV rows")
        for row in self.grid:
            if not isinstance(row, list) or len(row) != n or not all(finite(v) and 0 < v <= 5 for v in row):
                raise ValueError("Invalid surface IV data")

    def interpolate(self, years: float, log_strike: float) -> float | None:
        if not (
            self.years[0] <= years <= self.years[-1]
            and self.log_strikes[0] <= log_strike <= self.log_strikes[-1]
        ):
            return None
        i, t = _bracket(self.years, years)
        j, k = _bracket(self.log_strikes, log_strike)
        low, high = self.grid[i : i + 2]
        return (1 - t) * ((1 - k) * low[j] + k * low[j + 1]) + t * ((1 - k) * high[j] + k * high[j + 1])
