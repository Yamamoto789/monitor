"""Private, append-only observations. Never copied into the Pages build."""

from collections.abc import Iterable
from contextlib import closing
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import sqlite3
import subprocess

ROOT = Path(__file__).resolve().parents[2]
AGENT = ROOT / "runtime/research-agent"
DATA = AGENT.resolve() if AGENT.is_symlink() else ROOT / "runtime"
DB = DATA / "research.sqlite3"


def encode(row: object) -> str:
    return json.dumps(row, allow_nan=False, sort_keys=True, separators=(",", ":"))


def append(records: Iterable[tuple[str, str, dict, dict | None]], path: Path = DB) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS observations (
            id INTEGER PRIMARY KEY, series TEXT NOT NULL, observed TEXT NOT NULL,
            archived TEXT NOT NULL, metrics TEXT NOT NULL, chain_gzip BLOB)""")
        db.execute("CREATE INDEX IF NOT EXISTS series_time ON observations(series, observed, id)")
        db.execute("BEGIN IMMEDIATE")
        stamp = datetime.now(timezone.utc).isoformat()
        for series, observed, metrics, chain in records:
            value = encode(metrics)
            blob = gzip.compress(encode(chain).encode(), compresslevel=3, mtime=0) if chain else None
            last = db.execute(
                "SELECT metrics,chain_gzip FROM observations WHERE series=? AND observed=? ORDER BY id DESC LIMIT 1",
                (series, observed),
            ).fetchone()
            if last and last[0] == value:
                if last[1] == blob:
                    continue
                if chain and last[1] and json.loads(gzip.decompress(last[1]))["data"] == chain["data"]:
                    # Re-fetching an unchanged market after hours changes receipt timestamps only.
                    continue
            if last != (value, blob):
                db.execute(
                    "INSERT INTO observations(series,observed,archived,metrics,chain_gzip) VALUES(?,?,?,?,?)",
                    (series, observed, stamp, value, blob),
                )
        return db.total_changes


def local(snapshot: dict | None, path: Path = DB) -> None:
    if snapshot and not snapshot.get("stale_fallback") and snapshot.get("as_of"):
        state = snapshot["current_mechanical_state"]
        if state.get("score") is not None:
            append(
                [
                    (
                        "extended",
                        snapshot["as_of"],
                        {
                            "score": state["score"],
                            "factors": state.get("components"),
                            "rebalance": state.get("leveraged_etf_rebalance"),
                            "sources": snapshot.get("daily_price_sources"),
                            "weights": snapshot.get("weights"),
                        },
                        None,
                    )
                ],
                path,
            )


def price(snapshot: dict, rates: list) -> dict:
    """Use the exact browser pricer, retaining its inputs for replay."""
    result = subprocess.run(
        ["node", str(ROOT / "scripts/price_chain.cjs")],
        input=encode(dict(snapshot=snapshot, rates=rates)),
        text=True,
        capture_output=True,
        check=True,
        timeout=60,
    )
    return json.loads(result.stdout)


def quotes(snapshot: dict, rates: list, path: Path = DB) -> int:
    summary = price(snapshot, rates)
    return append([("spx", snapshot["timestamp"], summary, snapshot)], path)


def inventory(path: Path = DB) -> list[tuple]:
    if not path.exists():
        return []
    with closing(sqlite3.connect(path)) as db:
        return db.execute("""SELECT series, COUNT(DISTINCT observed), MIN(observed), MAX(observed),
            COUNT(*) FROM observations GROUP BY series""").fetchall()


def replay(stamp: str, path: Path = DB) -> dict:
    """Recompute the most recent archived revision for an exact timestamp."""
    if not path.exists():
        raise ValueError("No archive")
    with closing(sqlite3.connect(path)) as db:
        row = db.execute(
            "SELECT metrics,chain_gzip FROM observations WHERE series='spx' AND observed=? ORDER BY id DESC LIMIT 1",
            (stamp,),
        ).fetchone()
    if row is None:
        raise ValueError("Unknown SPX observation")
    expected = json.loads(row[0])
    rates = [expected["curve"]] if expected.get("curve") else []
    result = price(json.loads(gzip.decompress(row[1])), rates)
    return dict(
        stamp=stamp,
        identical=result == expected,
        net=result["net"],
        used=result["used"],
        coverage=result["coverage"],
        rateDate=result["rateDate"],
    )


def forecast(day: str, base: float, model: dict, path: Path = DB) -> None:
    fold = model["folds"][-1]
    if fold["start"] < model["freeze"] or fold["end"] != day:
        return
    metrics = dict(
        base=base,
        candidate=model["candidate"],
        weights=fold["weights"],
        trainedThrough=fold["trainedThrough"],
        target=model["target"],
    )
    append([("forecast", day, metrics, None)], path)
