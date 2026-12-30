"""Offline Python references for the collector integration tests."""
import sys
import json
from pathlib import Path
from datetime import date

root = Path.cwd()
sys.path[:0] = [str(root), str(root / "src")]
from pit_store import normalize_timestamp as stamp
from mechanical import research_store as store

args = json.load(sys.stdin)
op = args["op"]
if op == "replay":
    db = Path(args["db"])
    result = [store.quotes(args["chain"], args["rates"], db),
              store.replay(args["chain"]["timestamp"], db), store.inventory(db)]
elif op == "sessions":
    from scripts import collect_research
    from market_calendar import last_completed_us_session
    result = [[collect_research.quote_slot(stamp(t)), str(last_completed_us_session(stamp(t)))]
              for t in args["times"]]
elif op == "archive":
    from mechanical.archive import inspect_archive, capture
    folder = Path(args["dir"])
    row = capture("mechanical", args["payload"], stamp(args["received"]), folder)
    result = [row, inspect_archive(stamp(args["cutoff"]), folder, prices=args["bars"])]
elif op == "cboe":
    from unittest.mock import patch
    from datetime import datetime
    from data_sources import cboe
    with patch.object(cboe, "datetime", wraps=datetime) as clock:
        clock.now.return_value=stamp(args["now"])
        result=cboe._validated(args["raw"], "SPX", "US_EQUITY")
elif op == "marketdata":
    from data_sources import marketdata
    result=marketdata.convert(args["raw"], "SPX")
    result["source_metadata"]["received_at_utc"]=stamp(args["now"]).isoformat()
elif op == "occ":
    from data_sources.occ import parse_series, parse_volume
    day = date.fromisoformat(args["day"])
    result = [parse_series(args["series"], day), parse_volume(args["volume"], day)]
elif op == "fallback":
    from mechanical import snapshots
    from unittest.mock import patch
    from datetime import datetime
    with patch.object(snapshots,"datetime",wraps=datetime) as clock:
        clock.now.return_value=stamp(args["now"])
        result=snapshots.unavailable_snapshot(args["previous"],ValueError(args["reason"]))
        result["symbol"]="SPX"
elif op == "bars":
    import runpy
    fixtures = runpy.run_path(str(root / "rust/models/tests/parity.py"))
    result=[fixtures["make_bars"](args["symbols"]),fixtures["fixture"]()]
elif op == "baseline":
    from mechanical import research, pages_factors
    import runpy
    fixtures = runpy.run_path(str(root / "rust/models/tests/parity.py"))
    cutoff = date(2026,12,24)
    inputs = fixtures["inputs"](cutoff, 503)
    data = {url: inputs[name] for name,url in pages_factors.SOURCES.items()}
    intraday = {}
    rows, history, study = research.baseline(data.__getitem__, cutoff, intraday=intraday)
    result = [data, dict(rows=rows, history=history, study=study, intraday=intraday)]
elif op == "evaluate":
    from scripts import evaluate_models
    store.DB = Path(args["db"])
    result = evaluate_models.evaluate(None)
else:
    raise ValueError(op)
print(json.dumps(result, allow_nan=False))
