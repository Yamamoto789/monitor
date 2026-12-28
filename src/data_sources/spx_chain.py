"""Personal SPX/SPXW exports. Never publish provider data in the Pages artifact."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from data_sources.occ import ROOTS
from data_sources.option_contracts import finite
from market_calendar import last_completed_us_session

NY = ZoneInfo("America/New_York")


class ChainError(ValueError):
    """Safe to show without printing a provider response or credential."""


def delayed_session(now: datetime) -> date:
    # Free EOD reports are delayed by a day and generated at 17:15 ET.
    local = now.astimezone(NY) - timedelta(days=1)
    if (local.hour, local.minute) < (17, 15):
        local = local.replace(hour=0, minute=0)
    return last_completed_us_session(local)


def _contract(row: dict, session: date) -> str:
    expiry = row["expiration"]
    if isinstance(expiry, datetime):
        expiry = expiry.date()
    elif isinstance(expiry, str):
        expiry = date.fromisoformat(expiry)
    right = {"call": "C", "put": "P", "c": "C", "p": "P"}.get(str(row["right"]).lower())
    strike = row["strike"]
    if not finite(strike) or not 0 < strike < 100000:
        raise ChainError("Invalid strike")
    units = round(strike * 1000)
    if (
        not right
        or not 0 < units < 100000000
        or abs(units - strike * 1000) > 1e-6
        or not isinstance(expiry, date)
        or expiry < session
        or expiry.year > 2099
    ):
        raise ChainError("Invalid contract")
    return f"{row['symbol']}{expiry:%y%m%d}{right}{units:08d}"


def inventory(report: dict, now: datetime) -> dict:
    """Reference only. OCC explicitly identifies which rights exist for each strike."""
    options = []
    for row in report["series"]:
        for right in row["rights"]:
            code = _contract(dict(row, symbol=row["root"], right=right), now.astimezone(NY).date())
            options.append({"option": code, "open_interest": row["call_oi" if right == "C" else "put_oi"]})
    return {
        "source": "occ-series",
        "timestamp": now.isoformat(),
        "data": {"symbol": "SPX", "options": options},
    }


def _observed(value: datetime | str) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime):
        raise ChainError("Missing provider time")
    return value.astimezone(NY) if value.tzinfo else value.replace(tzinfo=NY)


def fetch_chain(client: Any, session: date, *, live: bool, verify: bool, now: datetime | None = None) -> dict:
    """Fetch each settlement class separately. Keep zero bids and count missing quotes."""
    options: dict[str, dict] = {}
    times = []
    for root in ROOTS:
        if live:
            frame = client.option_snapshot_quote(symbol=root, expiration="*", current_day_only=True)
        else:
            frame = client.option_history_eod(
                start_date=session, end_date=session, symbol=root, expiration="*"
            )
        deadline = (now or datetime.now(timezone.utc)) + timedelta(seconds=5)
        sides = set()
        for row in frame.iter_rows(named=True):
            code = _contract(row, session)
            if row["symbol"] != root or code in options:
                raise ChainError("Duplicate or wrong root")
            stamp = _observed(row["timestamp" if live else "created"])
            if stamp.date() != session or stamp > deadline:
                raise ChainError("Inconsistent session")
            times.append(stamp)
            bid, ask = row["bid"], row["ask"]
            # Invalid individual markets must not destroy the other expirations.
            if not finite(bid) or not finite(ask) or not 0 <= bid <= ask or ask == 0:
                bid = ask = None
            elif bid > 0:
                sides.add(code[-9])
            options[code] = {"option": code, "bid": bid, "ask": ask}
            if live:
                options[code]["quoted_at"] = stamp.isoformat()
        if sides != {"C", "P"}:
            raise ChainError(f"Missing two-sided quotes for {root}")
    if verify:
        reference = client.option_list_contracts(request_type="quote", date=session, symbol=list(ROOTS))
        expected = {_contract(row, session) for row in reference.iter_rows(named=True)}
        if expected != set(options):
            raise ChainError(
                f"Contract list mismatch: missing {len(expected - options.keys())}, "
                f"unexpected {len(options.keys() - expected)}"
            )
    return {
        "source": "theta-snapshot" if live else "theta-eod",
        "timestamp": max(times).astimezone(timezone.utc).isoformat(),
        "session": str(session),
        "verified": verify,
        "data": {"symbol": "SPX", "options": list(options.values())},
    }
