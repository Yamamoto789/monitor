"""
scheduler.py
------------
快照排程器:按 config/snapshot_schedule.json 定義的任務,在各市場收盤/報告公佈後
自動跑一次完整分析並存快照(snapshots/,與 --snapshot/--scan 格式互通)。
快照序列是 timeseries(--diff)、結構指紋(fingerprint.py)與 Wave Historical
Mapping 的共同數據地基——排程開始得越早,歷史可比樣本越早成形。

設計要點:
- **冪等**:每個任務每天最多執行一次(以「今天是否已有該標的的快照」判斷),
  所以用 cron 每小時跑 `--once` 也不會重複抓
- **失敗隔離**:單一任務失敗(資料源掛了/週末無數據)不影響其他任務,
  錯誤印到 stderr 並繼續
- 任務時間用 UTC(after_utc),避免各市場本地時區換算散落在配置裡出錯

用法:
    python scheduler.py --once           # 跑一輪到期任務後退出(推薦配 cron,每小時一次)
    python scheduler.py --loop 1800      # 常駐,每 30 分鐘檢查一次
    python scheduler.py --list           # 列出任務與到期狀態,不執行

cron 範例(每小時檢查):
    0 * * * * cd /path/to/options-intelligence && python3 scheduler.py --once >> snapshots/scheduler.log 2>&1
"""

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR / "src"))

CONFIG_DIR = ROOT_DIR / "config"
SNAPSHOTS_DIR = ROOT_DIR / "snapshots"


def load_schedule() -> dict:
    with open(CONFIG_DIR / "snapshot_schedule.json", "r", encoding="utf-8") as f:
        return json.load(f)


def snapshot_exists_on(symbol: str, snapshots_dir: Path, date_compact: str) -> bool:
    """該日期(YYYYMMDD)是否已有這個標的的快照(冪等判斷)"""
    root = Path(snapshots_dir)
    if not root.is_dir():
        return False
    return any(
        p.name.startswith(date_compact) and (p / f"{symbol}.json").is_file()
        for p in root.iterdir() if p.is_dir()
    )


def is_due(job: dict, now_utc: datetime, has_snapshot_today: bool) -> bool:
    """任務是否到期(純函數,方便單元測試):
    今天是任務定義的星期 且 已過 after_utc 且 今天還沒抓過"""
    if has_snapshot_today:
        return False
    if now_utc.weekday() not in job["weekdays"]:
        return False
    hh, mm = map(int, job["after_utc"].split(":"))
    return (now_utc.hour, now_utc.minute) >= (hh, mm)


def validate_snapshot_session(result: dict) -> None:
    """Do not archive a holiday/weekend/pre-close quote as a daily close."""
    if result.get("market") == "CRYPTO":
        return
    state = result.get("intraday_outlook", {}).get("session", {}).get("state")
    if state != "closed":
        raise RuntimeError(f"post-close snapshot requires session state=closed, got {state or 'missing'}")


def run_job(job: dict) -> Path:
    """執行單一任務:完整分析 + 存快照,回傳快照路徑"""
    from main import run_live  # 延遲 import,--list 不需要載入整個引擎
    from timeseries import save_snapshot

    result = run_live(job["symbol"], source=job["source"])
    validate_snapshot_session(result)
    return save_snapshot(result, SNAPSHOTS_DIR)


def run_once(now_utc: datetime = None) -> dict:
    """跑一輪:執行全部到期任務,回傳統計(供 --once 與 --loop 共用)。
    注意兩個時鐘的分工:到期判斷(after_utc/weekday)用 UTC;
    冪等查重用**本地日期**——因為 save_snapshot 的目錄名是本地時間,
    查重必須和快照命名用同一個時鐘,否則跨時區永遠查不到今天的快照。"""
    now_utc = now_utc or datetime.now(timezone.utc)
    date_compact = datetime.now().strftime("%Y%m%d")
    stats = {"ran": [], "skipped": [], "failed": []}

    for job in load_schedule()["jobs"]:
        name = f"{job['symbol']}@{job['source']}"
        has_today = snapshot_exists_on(job["symbol"], SNAPSHOTS_DIR, date_compact)
        if not is_due(job, now_utc, has_today):
            stats["skipped"].append(name)
            continue
        try:
            path = run_job(job)
            stats["ran"].append(name)
            print(f"[{now_utc.isoformat()}] {name} -> {path}", file=sys.stderr)
        except Exception as exc:  # 失敗隔離:單一資料源掛掉不影響其他任務
            stats["failed"].append({"job": name, "error": str(exc)})
            print(f"[{now_utc.isoformat()}] {name} FAILED: {exc}", file=sys.stderr)

    return stats


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]

    if "--list" in args:
        now_utc = datetime.now(timezone.utc)
        date_compact = datetime.now().strftime("%Y%m%d")  # 查重用本地日期,同 run_once
        for job in load_schedule()["jobs"]:
            has_today = snapshot_exists_on(job["symbol"], SNAPSHOTS_DIR, date_compact)
            due = is_due(job, now_utc, has_today)
            state = "今日已抓" if has_today else ("到期,待執行" if due else "未到期")
            print(f"{job['symbol']:>8} @{job['source']:<8} after {job['after_utc']} UTC "
                  f"weekdays={job['weekdays']} -> {state}")
        return

    if "--loop" in args:
        idx = args.index("--loop")
        interval = int(args[idx + 1]) if idx + 1 < len(args) else 1800
        print(f"scheduler 常駐中,每 {interval}s 檢查一次(Ctrl+C 停止)", file=sys.stderr)
        while True:
            run_once()
            time.sleep(interval)

    # 預設 --once
    stats = run_once()
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
