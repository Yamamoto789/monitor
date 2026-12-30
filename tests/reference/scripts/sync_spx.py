"""Fetch personal quotes locally. Credentials stay on the collecting host."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from data_sources import dxfeed_demo, dxfeed_live, occ, spx_chain
from market_calendar import is_us_session


def save(snapshot: dict, path: Path) -> None:
    encoded = json.dumps(snapshot, allow_nan=False, separators=(",", ":"))
    if path.exists():
        previous = json.loads(path.read_text())
        if datetime.fromisoformat(previous["timestamp"]) > datetime.fromisoformat(snapshot["timestamp"]):
            raise spx_chain.ChainError("Refusing older data")
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(encoded)
            f.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def sync(mode: str, verify: bool, feed: dxfeed_live.LiveFeed | None = None) -> None:
    now = datetime.now(timezone.utc)
    if mode == "dx-live":
        if feed is None:
            raise spx_chain.ChainError("缺少 dxFeed 授權連線")
        result = feed.snapshot()
        if verify:
            print(json.dumps(dxfeed_live.verify_pricing(result)), flush=True)
    elif mode == "dx-demo":
        result = dxfeed_demo.fetch_chain(strict=verify)
    elif mode == "inventory":
        result = spx_chain.inventory(occ.fetch_series(), datetime.now(timezone.utc))
    else:
        if not os.environ.get("THETADATA_API_KEY", "").strip():
            raise spx_chain.ChainError("未設定 THETADATA_API_KEY。未下載報價。")
        live = mode == "snapshot"
        session = now.astimezone(spx_chain.NY).date() if live else spx_chain.delayed_session(now)
        if not is_us_session(session):
            raise spx_chain.ChainError("Today is not a trading session")
        try:
            sdk = import_module("thetadata")
        except ModuleNotFoundError:
            raise spx_chain.ChainError("需要 Python 3.12 以上與 thetadata 套件。") from None
        client = sdk.ThetaClient(api_key=os.environ["THETADATA_API_KEY"].strip(), timeout=60)
        try:
            result = spx_chain.fetch_chain(client, session, live=live, verify=verify)
        finally:
            client.close()
    name = f"{mode}-verified" if verify else mode
    path = ROOT / "runtime" / "spx" / f"{name}.json"
    save(result, path)
    rows = result["data"]["options"]
    valid = sum(0 < (r.get("bid") or 0) <= (r.get("ask") or 0) for r in rows)
    print(f"{path} · {result['timestamp']} · {len(rows)} 份合約 · 有效雙向報價 {valid}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("inventory", "eod", "snapshot", "dx-demo", "dx-live"))
    parser.add_argument(
        "--verify",
        action="store_true",
        help="dx-live 另核對定價、OI 覆蓋與事件年齡，ThetaData 核對同日報價清單，dx-demo 要求 OCC 每份合約均有買賣價（含零買價）",
    )
    parser.add_argument("--watch", action="store_true", help="持續更新，Ctrl+C 停止")
    args = parser.parse_args()
    if args.mode == "inventory" and args.verify:
        parser.error("inventory 只有 OCC 系列，不支援報價清單比對")
    feed = None
    if args.mode == "dx-live":
        try:
            feed = dxfeed_live.LiveFeed(os.getenv("DXFEED_HOST", ""), os.getenv("DXFEED_TOKEN", ""))
        except spx_chain.ChainError as exc:
            parser.error(str(exc))
    while True:
        try:
            sync(args.mode, args.verify, feed)
            if not args.watch:
                return 0
        except Exception as exc:
            # SDK/network exceptions can contain private account information.
            detail = str(exc) if isinstance(exc, spx_chain.ChainError) else type(exc).__name__
            print(f"更新失敗，未替換檔案。{detail}", file=sys.stderr)
            if not args.watch or (
                not os.environ.get("THETADATA_API_KEY") and args.mode in ("snapshot", "eod")
            ):
                return 1
        time.sleep({"dx-live": 30, "snapshot": 900, "dx-demo": 900}.get(args.mode, 3600))


if __name__ == "__main__":
    raise SystemExit(main())
