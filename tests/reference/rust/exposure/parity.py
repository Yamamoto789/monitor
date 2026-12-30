"""Offline reference for the opt-in Rust differential test. No real market data."""
import json
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "src")]
from data_sources import cboe
from monitor_api import spx

HEADER = """Standard & Poor's 500 Index,"Last: 7,000.00",Change: 1.2
"Date: December 24, 2026, 1:15 PM EST",Bid: 6998,Ask: 7001
Expiration Date,Calls,Last Sale,Net,Bid,Ask,Volume,IV,Delta,Gamma,Open Interest,Strike,Puts,Last Sale,Net,Bid,Ask,Volume,IV,Delta,Gamma,Open Interest
"""


def pair(expiry="20261228", root="SPXW", strike=7000, call=15, put=7):
    code = root + expiry[2:]
    k = f"{int(strike * 1000):08}"
    day = datetime.strptime(expiry, "%Y%m%d").strftime("%a %b %d %Y")
    return (
        f"{day},{code}C{k},8,0,10,12,12,20%,0.5,0.1,{call},{strike},"
        f"{code}P{k},6,0,9,11,15,0.22,-0.5,0.1,{put}\n"
    )


BODY = HEADER + pair()
NOW = "2026-12-24T18:20:00.123456+00:00"
cases = []


def case(name, body, dealer=None, now=NOW):
    sample = dict(name=name, body=body, dealer=dealer, now=now)
    with (
        patch.object(cboe, "datetime", wraps=datetime) as received,
        patch.object(spx, "datetime", wraps=datetime) as evaluated,
        patch("urllib.request.urlopen", side_effect=AssertionError),
    ):
        received.now.return_value = evaluated.now.return_value = datetime.fromisoformat(now)
        try:
            sample["output"] = spx.analyze_csv(body.encode(), dealer)
        except ValueError as exc:
            sample["error"] = str(exc)
    cases.append(sample)


chain = HEADER + "".join(
    pair(expiry, root, 6810 + 25 * i, 5 + 2 * i, 60 - 3 * i)
    for expiry, root in (("20261228", "SPXW"), ("20270115", "SPX"))
    for i in range(17)
)
for choice in (None, "", "heuristic_dealer_long_call_short_put", "unsigned_absolute_gamma",
               "heuristic_dealer_short_options", "user_supplied_sign", "unknown"):
    case(str(choice), chain, choice)
case("bom", "\ufeff\n" + BODY.replace("\n", "\r\n"))
case("mixed", BODY + pair(root="SPX", put=0) + pair(strike=7230).replace("20%", "301%"))
case("short-day", BODY.replace("1:15 PM", "12:59 PM") + pair("20261224") + pair("20261224", "SPX"))
case("short-gamma", HEADER + pair(call=0))
case("neutral", (HEADER + pair(call=7)).replace("0.22", "0.2"))
case("no-gamma", HEADER + pair(strike=1))
case("no-oi", HEADER + pair(call=0, put=0))
case("dst", HEADER.replace("December 24, 2026, 1:15 PM EST", "Mar 6 2026 15:30:22 ET")
     + pair("20260309"), now="2026-03-06T20:30:22+00:00")
case("summer", HEADER.replace("December 24, 2026, 1:15 PM EST", "Jun 22 2026 10:05AM EDT")
     + pair("20260622"), now="2026-06-22T14:05:03+00:00")
case("holiday", BODY, now="2026-12-28T20:59:00+00:00")
case("duplicate", BODY + pair())
case("expired", HEADER + pair("20261224"))
for old, new in (
    ("SPXW", "SPY"), ("1:15 PM", "1:25 PM"), ("EST", "EDT"), (",7000,", ",7001,"),
    (",10,12,", ",13,12,"), ("20%", ""), ("Open Interest", "Other"),
    ("261228C", "261228P"), ("0.22", "NaN"), ("12,20%", "1.2,20%"),
    ("7,000", "70,00"), ("7,000.00", "-"), ("EST\"", "EST\"junk"), ("1:15 PM", "0:15 AM"),
    ("Standard & Poor's 500", "SPXY"), ("1:15 PM", "1:15"), ("261228", "261232"),
):
    case(old + " -> " + new, BODY.replace(old, new))
print(json.dumps(cases, allow_nan=False))
