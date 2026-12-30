"""
src/data_sources/ibkr.py
-------------------------
IB_BAO 專案（跑在同一台機器、常駐連線 Interactive Brokers Gateway 的即時選擇權
報價服務）的資料源 adapter。把 IB_BAO 的 REST API 回傳的資料轉成本專案標準的
input schema（normalize.py 吃的格式）。

端點（預期 IB_BAO 的 uvicorn 服務已在同機執行）：
- POST http://127.0.0.1:8000/api/watch/{symbol}  確保 IB_BAO 的常駐 daemon 切到這檔 symbol
- GET  http://127.0.0.1:8000/api/metrics?symbol={symbol}  拿目前每個合約的最新快照

已知限制：
- IB_BAO 同一時間只會盯著一檔 symbol，所以每次呼叫都要先切換，不能省略；
  切換本身需要幾秒鐘（IB_BAO 要重新跟 IBKR 訂閱新合約），比 cboe.py 慢
- IB_BAO 服務沒開、或 IBKR Gateway 沒連線時，watch/metrics 兩個請求都會失敗，
  失敗時回報錯誤，避免把不同來源的資料混入 IBKR 快取
"""

import json
import urllib.error
import urllib.request
from data_sources.http_client import urlopen

IB_BAO_BASE_URL = "http://127.0.0.1:8000"
WATCH_TIMEOUT_SECONDS = 30.0
METRICS_TIMEOUT_SECONDS = 10.0


def _switch_symbol(symbol: str, timeout: float = WATCH_TIMEOUT_SECONDS) -> None:
    url = f"{IB_BAO_BASE_URL}/api/watch/{symbol.strip().upper()}"
    req = urllib.request.Request(url, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("detail", str(exc))
        except (TimeoutError, json.JSONDecodeError):
            detail = str(exc)
        raise RuntimeError(f"IB_BAO 無法切換到 '{symbol}': {detail}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"IB_BAO 服務無法連線（{IB_BAO_BASE_URL}）：{exc}") from exc


def fetch_raw(symbol: str, timeout: float = METRICS_TIMEOUT_SECONDS) -> list:
    """先確保 IB_BAO 切到這檔 symbol，再抓目前的合約快照（IB_BAO 標準的 OptionMetric 欄位）。"""
    _switch_symbol(symbol)

    url = f"{IB_BAO_BASE_URL}/api/metrics?symbol={symbol.strip().upper()}"
    try:
        with urlopen(url, timeout=timeout) as resp:
            rows = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"IB_BAO 服務無法連線（{IB_BAO_BASE_URL}）：{exc}") from exc

    if not rows:
        raise RuntimeError(f"IB_BAO 目前沒有 '{symbol}' 的任何合約資料（可能剛切換、還沒收到 tick）")

    return rows


def _convert_option(row: dict) -> dict:
    bid = row.get("bid") or 0.0
    ask = row.get("ask") or 0.0
    mid = row.get("mid_price")
    if mid is None:
        mid = (bid + ask) / 2 if (bid or ask) else 0.0

    return {
        "expiration": row["expiry"],
        "strike": row["strike"],
        "type": "call" if row["right"] == "C" else "put",
        "bid": bid,
        "ask": ask,
        "mid": round(mid, 6),
        "iv": row.get("iv"),
        "volume": int(row.get("volume") or 0),
        "open_interest": int(row.get("open_interest") or 0),
        "greeks": {"delta": row.get("delta")},
    }


def convert_to_standard_schema(
    rows: list,
    market: str = "US_EQUITY",
    skip_zero_bid: bool = True,
    skip_zero_iv: bool = True,
    skip_stale: bool = True,
) -> dict:
    """
    把 IB_BAO /api/metrics 回傳的 list 轉成本專案 normalize.py 吃的標準 input schema
    （純函數，不打網路，方便單元測試）。
    - skip_zero_bid=True 時濾掉 bid<=0 的合約：這種合約沒有真實買方報價，
      (ask-bid)/mid 這類相對價差公式在 bid=0 時會恆等於 2.0(數學上的常數，
      跟實際報價高低無關)，導致 signals.py 把這類合約誤判成流動性異常，
      跟 cboe.py 的 skip_zero_bid 是同一個道理（見該檔案的說明）
    - skip_zero_iv=True 時濾掉「沒有 delta 而且 iv 也缺失/無效」的合約：
      normalize.py 只有在 greeks.delta 缺失時才會用 iv 算 BSM fallback delta，
      IBKR 對冷門/深度價外合約有時兩者都拿不到，此時 black_scholes_merton_delta
      會直接對 `iv <= 0` 做比較而在 iv=None 時丟出 TypeError，把整個分析中斷。
      跟 cboe.py 的 skip_zero_iv 不同的是：這裡只在「delta 也沒有」時才濾掉，
      因為只要 IBKR 已經提供真實 delta，iv 是否缺失就不影響 normalize.py 的行為，
      不該平白丟掉一筆已經有真實 delta 的合約
    - skip_stale=True 時濾掉 IB_BAO 標記 is_stale 的合約：這種合約很久沒收到新的
      tick（IB_BAO 對「多久算舊」的判斷見 pipeline.transform.STALE_THRESHOLD_SECONDS），
      它的 bid/ask/iv 全部都是過期的，不只是 underlying_price 的問題，不該當成
      現在的市場狀況納入分析。同時，選 underlying_price 的參考列時也優先挑
      「非過期」的那一列——同一檔標的的不同合約，有的剛更新、有的還停留在很久
      以前最後一次收到 tick 的舊資料，隨便挑一列的 underlying_price 可能挑到舊的
    """
    if not rows:
        raise ValueError("cannot convert an empty rows list")

    fresh_with_underlying = [
        r for r in rows if not r.get("is_stale") and r.get("underlying_price") is not None
    ]
    if fresh_with_underlying:
        with_underlying = fresh_with_underlying[0]
    else:
        with_underlying = next((r for r in rows if r.get("underlying_price") is not None), rows[0])

    option_rows = [r for r in rows if not r.get("is_stale")] if skip_stale else rows
    options = [_convert_option(row) for row in option_rows]
    if skip_zero_bid:
        options = [
            opt for opt in options
            if opt["bid"] > 0 and opt["ask"] > 0 and opt["ask"] >= opt["bid"]
        ]
    if skip_zero_iv:
        options = [
            opt
            for opt in options
            if opt["greeks"]["delta"] is not None or (opt["iv"] is not None and opt["iv"] > 0)
        ]

    used_fresh_price = bool(fresh_with_underlying)
    analysis_price = {
        "value": with_underlying.get("underlying_price"),
        "source_field": "underlying_price",
        "kind": "live_quote",
        "timestamp": with_underlying.get("timestamp"),
        "is_fallback": not used_fresh_price,
        "intraday_eligible": used_fresh_price,
        "label": "IB_BAO 即時報價" if used_fresh_price else "IB_BAO 過期報價（無新鮮資料可用）",
    }
    if not used_fresh_price:
        analysis_price["fallback_reason"] = "no non-stale contract available for this symbol"

    return {
        "symbol": rows[0]["symbol"],
        "market": market,
        "underlying_price": with_underlying.get("underlying_price"),
        "timestamp": with_underlying["timestamp"],
        "options": options,
        "source_metadata": {
            "provider": "IB_BAO (Interactive Brokers, live)",
            "analysis_price": analysis_price,
        },
    }


def fetch_and_convert(symbol: str, market: str = "US_EQUITY") -> dict:
    """一步到位：確保 IB_BAO 切到這檔 symbol + 抓資料 + 轉換成本專案標準 schema"""
    rows = fetch_raw(symbol)
    return convert_to_standard_schema(rows, market)


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    symbol = sys.argv[1] if len(sys.argv) > 1 else "AAPL"
    standardized = fetch_and_convert(symbol)
    print(json.dumps(standardized, indent=2, ensure_ascii=False))
