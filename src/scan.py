"""
scan.py
-------
第五階段：橫斷面掃描一批股票，排序找出相對異常的，並寫快照供未來時間序列比對。

職責分離：
- resolve_ticker_list() / _rank_key() / rank_results() / format_scan_table()：
  純函數，不打網路，不依賴 main.py
- run_scan()：唯一碰 I/O(檔案寫入)的地方，透過 fetch_fn 參數依賴注入「怎麼抓一檔
  股票的完整分析結果」，不 import main.py，維持 main.py 依賴 src/ 而非反過來的方向
"""

from collections.abc import Callable
import json
import re
from datetime import datetime
from pathlib import Path

_SAFE_TICKER_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")


def resolve_ticker_list(arg: str, config_dir: Path) -> list:
    """
    若 config_dir/watchlists/<arg>.json 存在，讀取其 tickers 欄位；
    否則把 arg 當成逗號分隔的任意清單(去空白、轉大寫)。
    """
    watchlist_path = config_dir / "watchlists" / f"{arg}.json"
    if watchlist_path.exists():
        with open(watchlist_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data["tickers"]

    return [t.strip().upper() for t in arg.split(",") if t.strip()]


_TAIL_RISK_WEIGHT = {"high": 2, "elevated": 1, "normal": 0}
_SIGNAL_SEVERITY_WEIGHT = {"high": 2, "medium": 1}


def _rank_key(result: dict) -> tuple[int, int, int]:
    tail_risk = result["summary"]["tail_risk"]
    signals = result["signals"]
    tail_risk_weight = _TAIL_RISK_WEIGHT.get(tail_risk, -1)
    max_signal_weight = max(
        (_SIGNAL_SEVERITY_WEIGHT.get(s["severity"], 0) for s in signals),
        default=0,
    )
    return (tail_risk_weight, max_signal_weight, len(signals))


def rank_results(results: list) -> list:
    """依 tail_risk -> 最高訊號嚴重度 -> 訊號數量，由高到低排序"""
    return sorted(results, key=_rank_key, reverse=True)


def format_scan_table(ranked: list, failed: list) -> str:
    """把排序後的掃描結果格式化成純文字表格，取代印整包 JSON"""
    lines = []
    header = (
        f"{'Symbol':<8} {'Price':>10} {'Expectation':<20} "
        f"{'TailRisk':<10} {'Skew':<12} {'VolRegime':<10} {'Signals':>7}"
    )
    lines.append(header)
    lines.append("-" * len(header))

    for r in ranked:
        summary = r["summary"]
        lines.append(
            f"{r['symbol']:<8} {r['underlying_price']:>10.2f} "
            f"{summary['market_expectation']:<20} {summary['tail_risk']:<10} "
            f"{summary['skew_direction']:<12} {summary['volatility_regime']:<10} "
            f"{len(r['signals']):>7}"
        )

    if failed:
        lines.append("")
        lines.append("無法取得資料：")
        for f in failed:
            lines.append(f"  {f['symbol']}: {f['error']}")

    return "\n".join(lines)


def _validate_result_shape(result: dict) -> None:
    """
    驗證 fetch_fn 回傳的形狀是否符合 run_scan 後續排序/彙整需要的欄位。
    格式不符會丟出 KeyError，讓呼叫端把這個 ticker 當成失敗處理並繼續下一檔，
    而不是等到迴圈結束後排序/彙整階段才讓整個掃描崩潰。
    """
    _ = result["symbol"]
    _ = result["underlying_price"]
    _ = result["summary"]["tail_risk"]
    _ = result["summary"]["market_expectation"]
    _ = result["summary"]["skew_direction"]
    _ = result["summary"]["volatility_regime"]
    _ = result["signals"]


def run_scan(
    tickers: list, fetch_fn: Callable, snapshot_dir: Path, now_fn: Callable[[], datetime] = datetime.now
) -> dict:
    """
    逐檔呼叫 fetch_fn(ticker)：成功寫快照檔並收進排序結果，失敗記錄錯誤並繼續，
    不中斷整個掃描。同時把排序結果 + 失敗清單寫成 _scan_summary.json(輕量摘要，
    供未來時間序列比對只需讀這個檔案，不用重新解析每檔完整 JSON)。

    now_fn 預設為 datetime.now，可在測試時注入固定時間來驗證時間戳衝突處理。
    """
    timestamp = now_fn().strftime("%Y%m%d_%H%M%S")
    run_dir = snapshot_dir / timestamp
    suffix = 1
    while run_dir.exists():
        # 同一秒內執行第二次掃描時，避免用同一個資料夾把兩次結果覆蓋/合併
        run_dir = snapshot_dir / f"{timestamp}_{suffix}"
        suffix += 1
    run_dir.mkdir(parents=True)

    succeeded = []
    failed = []
    for ticker in tickers:
        if not _SAFE_TICKER_PATTERN.match(ticker):
            # ticker 會被直接當成檔名的一部分(f"{ticker}.json")，不做這層檢查的話
            # 含有路徑分隔符的字串可能讓寫檔路徑跳脫 snapshot 資料夾
            failed.append({
                "symbol": ticker,
                "error": "ValueError: ticker 含有不允許的字元(僅接受英數字、句點、連字號)",
            })
            continue

        try:
            result = fetch_fn(ticker)
            _validate_result_shape(result)
        except Exception as e:
            failed.append({"symbol": ticker, "error": f"{type(e).__name__}: {e}"})
            continue

        succeeded.append(result)
        with open(run_dir / f"{ticker}.json", "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2, ensure_ascii=False)

    ranked = rank_results(succeeded)

    summary_rows = [
        {
            "symbol": r["symbol"],
            "underlying_price": r["underlying_price"],
            "market_expectation": r["summary"]["market_expectation"],
            "tail_risk": r["summary"]["tail_risk"],
            "skew_direction": r["summary"]["skew_direction"],
            "volatility_regime": r["summary"]["volatility_regime"],
            "num_signals": len(r["signals"]),
        }
        for r in ranked
    ]
    scan_summary = {"timestamp": timestamp, "ranked": summary_rows, "failed": failed}
    with open(run_dir / "_scan_summary.json", "w", encoding="utf-8") as f:
        json.dump(scan_summary, f, indent=2, ensure_ascii=False)

    return {"ranked": ranked, "failed": failed, "snapshot_path": run_dir}
