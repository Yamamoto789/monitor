"""Build a small SPX subscription index. No exchange IDs, prices or positions in Pages."""

from __future__ import annotations

import csv
import json
import re
import subprocess
import tempfile
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

URL = "https://cdn.cboe.com/data/us/options/market_statistics/symbol_reference/cone-all-series.csv"
PREVIOUS = "https://yamamoto789.github.io/monitor/series.json"
OUTPUT = Path(__file__).resolve().parents[1] / "docs/series.json"
NY = ZoneInfo("America/New_York")
OSI = re.compile(r"(SPX   |SPXW  )(\d{6})([CP])(\d{8})", re.ASCII)


def parse(lines: Iterable[str], day: date) -> dict:
    """Store strikes in integer thousandths, only when both rights are listed."""
    groups: dict[str, dict[int, set[str]]] = {}
    rows = csv.reader(lines, strict=True)
    if next(rows, [])[:3] != ["Cboe Symbol", "OSI Symbol", "Underlying"]:
        raise ValueError("Unexpected C1 header")
    for row in rows:
        if len(row) < 3 or row[2] != "SPX":
            continue
        match = OSI.fullmatch(row[1])
        if not match:
            if row[1][:6].strip() in ("SPX", "SPXW"):
                raise ValueError("Malformed SPX identifier")
            continue
        root, digits, side, raw = match.groups()
        expiry = date(2000 + int(digits[:2]), int(digits[2:4]), int(digits[4:]))
        if expiry < day:
            continue
        strike = int(raw)
        sides = groups.setdefault(root.strip() + digits, {}).setdefault(strike, set())
        if not strike or side in sides:
            raise ValueError("Invalid or duplicate C1 contract")
        sides.add(side)
    if not groups or any(
        len(sides) != 2 for group in groups.values() for sides in group.values()
    ):
        raise ValueError("Incomplete C1 call/put pairs")
    series = {key: sorted(group) for key, group in sorted(groups.items())}
    return {
        "date": day.isoformat(),
        "count": 2 * sum(map(len, series.values())),
        "series": series,
    }


def download(folder: Path, now: datetime) -> dict:
    headers, body = folder / "headers", folder / "series.csv"
    subprocess.run(
        [
            "curl",
            "-fsSL",
            "--proto",
            "=https",
            "--max-time",
            "100",
            "--retry",
            "1",
            "--max-filesize",
            "200000000",
            "-D",
            str(headers),
            "-o",
            str(body),
            URL,
        ],
        check=True,
    )
    stamps = re.findall(
        r"^last-modified: (.+)$", headers.read_text(), flags=re.IGNORECASE | re.MULTILINE
    )
    if not stamps:
        raise ValueError("C1 file date missing")
    stamp = parsedate_to_datetime(stamps[-1])
    if stamp > now + timedelta(minutes=5) or stamp < now - timedelta(days=6):
        raise ValueError("Invalid C1 file date")
    with body.open(encoding="utf-8-sig", newline="") as stream:
        return parse(stream, stamp.astimezone(NY).date())


def validate(data: dict, today: date) -> dict:
    day = date.fromisoformat(data["date"])
    groups = data["series"]
    if not today - timedelta(days=6) <= day <= today or not 30 <= len(groups) <= 300:
        raise ValueError("Stale or incomplete C1 directory")
    roots = set()
    for key, strikes in groups.items():
        if not re.fullmatch(r"SPXW?[0-9]{6}", key):
            raise ValueError("Invalid root")
        roots.add(key[:-6])
        if date(2000 + int(key[-6:-4]), int(key[-4:-2]), int(key[-2:])) < day:
            raise ValueError("Expired series")
        if not strikes or not all(
            type(s) is int and 0 < s < 100000000 for s in strikes
        ):
            raise ValueError("Invalid strike")
        if strikes != sorted(set(strikes)):
            raise ValueError("Duplicate or unsorted strikes")
    count = 2 * sum(map(len, groups.values()))
    if (
        count != data["count"]
        or not 10000 <= count <= 60000
        or roots != {"SPX", "SPXW"}
    ):
        raise ValueError("Unexpected C1 coverage")
    return {"date": day.isoformat(), "count": count, "series": groups}


def main() -> None:
    now = datetime.now(timezone.utc)
    today = now.astimezone(NY).date()
    errors = (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        csv.Error,
        subprocess.CalledProcessError,
    )
    try:
        with tempfile.TemporaryDirectory() as tmp:
            data = validate(download(Path(tmp), now), today)
    except errors as exc:
        print(f"::warning::C1 download failed ({exc}), trying previous dated index")
        try:
            previous = subprocess.check_output(
                [
                    "curl",
                    "-fsS",
                    "--max-time",
                    "15",
                    "--max-filesize",
                    "1000000",
                    PREVIOUS,
                ]
            )
            data = validate(json.loads(previous), today)
        except errors:
            print("::warning::No usable SPX index. Other dashboards remain available.")
            OUTPUT.unlink(missing_ok=True)
            return
    OUTPUT.write_text(json.dumps(data, separators=(",", ":")))
    print("C1", data["date"], len(data["series"]), data["count"])


if __name__ == "__main__":
    main()
