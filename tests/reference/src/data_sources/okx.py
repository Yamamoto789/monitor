"""
src/data_sources/okx.py
-----------------------
OKX 公開 API 的資料源 adapter：把 OKX 回傳的原始 JSON 轉換成本專案標準的
input schema（normalize.py 吃的格式）。

主要用途有二：
1. 獨立資料源（`--live BTC --source okx`）
2. 與 Deribit 做交叉驗證的第二資料源（`--cross-check`，見 src/data_sources/cross_check.py）——
   兩家交易所各自獨立定價，同一 (expiration, strike, type) 的 mark IV 若明顯背離，
   代表其中一邊資料異常或流動性失真，用來把關資料品質

端點（公開、即時、免 API 金鑰），OKX 把行情拆在三個端點，需合併：
- /api/v5/public/opt-summary?instFamily={BTC-USD}   -> markVol 與原生 greeks（deltaBS 等）
- /api/v5/market/tickers?instType=OPTION&instFamily={BTC-USD} -> bid/ask/24h成交量
- /api/v5/public/open-interest?instType=OPTION&instFamily={BTC-USD} -> 持倉量
- /api/v5/market/index-tickers?instId={BTC-USD}     -> 現貨指數價（頂層 underlying_price）

對應 market = "CRYPTO"（config/market_params.json）。

格式細節：
- OKX 所有數值欄位都是字串，需轉型；空字串代表無值
- opt-summary 同時提供幣本位 delta 與 Black-Scholes delta（deltaBS），
  本專案的 greeks.delta 慣例是 BS delta（與 normalize.py fallback 同一量綱），取 deltaBS，
  走 delta_source = "provided" 路徑（CRYPTO 市場「greeks 原生提供、優先信任」的設計）
- markVol 已是小數（0.41 = 41%），不需要像 Deribit 除以 100
- bid/ask 以幣本位計價，量綱議題同 deribit.py 說明
- instId 格式如 "BTC-USD-270326-90000-C"，到期日是 YYMMDD
"""

from typing import Any
import json
import re
import urllib.request
from data_sources.http_client import urlopen
from datetime import datetime, timezone
from pathlib import Path


CONFIG_DIR = Path(__file__).resolve().parent.parent.parent / "config"

OKX_BASE = "https://www.okx.com"
OPT_SUMMARY_ENDPOINT = OKX_BASE + "/api/v5/public/opt-summary?instFamily={inst_family}"
TICKERS_ENDPOINT = OKX_BASE + "/api/v5/market/tickers?instType=OPTION&instFamily={inst_family}"
OPEN_INTEREST_ENDPOINT = OKX_BASE + "/api/v5/public/open-interest?instType=OPTION&instFamily={inst_family}"
INDEX_TICKER_ENDPOINT = OKX_BASE + "/api/v5/market/index-tickers?instId={inst_family}"

# OKX 期權代碼格式，例如 "BTC-USD-270326-90000-C"：
# 標的族(幣種-計價幣) - 到期日YYMMDD - 履約價 - C/P
_INST_ID_RE = re.compile(
    r"^(?P<family>[A-Z0-9]+-[A-Z0-9]+)-(?P<date>\d{6})-(?P<strike>\d+(?:\.\d+)?)-(?P<type>[CP])$"
)


def load_data_source_params() -> dict:
    with open(CONFIG_DIR / "data_source_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


def _http_get_json(url: str, timeout: float) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if payload.get("code") not in (None, "0"):
        raise RuntimeError(f"OKX API 回傳錯誤 code={payload.get('code')}: {payload.get('msg')}")
    return payload


def fetch_raw(currency: str, timeout: float = 15.0) -> dict:
    """打 OKX 公開 API（4 個端點），回傳各端點原始 data 列表與指數價"""
    inst_family = f"{currency.upper()}-USD"
    opt_summary = _http_get_json(OPT_SUMMARY_ENDPOINT.format(inst_family=inst_family), timeout)
    tickers = _http_get_json(TICKERS_ENDPOINT.format(inst_family=inst_family), timeout)
    open_interest = _http_get_json(OPEN_INTEREST_ENDPOINT.format(inst_family=inst_family), timeout)
    index = _http_get_json(INDEX_TICKER_ENDPOINT.format(inst_family=inst_family), timeout)

    return {
        "currency": currency.upper(),
        "opt_summary": opt_summary["data"],
        "tickers": tickers["data"],
        "open_interest": open_interest["data"],
        "index_price": float(index["data"][0]["idxPx"]),
    }


def parse_inst_id(inst_id: str) -> dict:
    """解析 OKX 期權代碼，回傳 {family, expiration, type, strike}"""
    match = _INST_ID_RE.match(inst_id)
    if not match:
        raise ValueError(f"無法解析的 OKX 期權代碼: {inst_id}")

    d = match.group("date")
    expiration = f"20{d[0:2]}-{d[2:4]}-{d[4:6]}"
    option_type = "call" if match.group("type") == "C" else "put"

    return {
        "family": match.group("family"),
        "expiration": expiration,
        "type": option_type,
        "strike": float(match.group("strike")),
    }


def _to_float(value: Any) -> float:
    """OKX 數值欄位都是字串，空字串代表無值"""
    if value in (None, ""):
        return 0.0
    return float(value)


def _convert_option(inst_id: str, summary: dict, ticker: dict, oi: dict) -> dict:
    parsed = parse_inst_id(inst_id)
    bid = _to_float(ticker.get("bidPx"))
    ask = _to_float(ticker.get("askPx"))
    mid = (bid + ask) / 2 if (bid or ask) else 0.0

    mark_vol = summary.get("markVol")
    iv = float(mark_vol) if mark_vol not in (None, "") else None

    delta_bs = summary.get("deltaBS")
    delta = float(delta_bs) if delta_bs not in (None, "") else None

    return {
        "expiration": parsed["expiration"],
        "strike": parsed["strike"],
        "type": parsed["type"],
        "bid": bid,
        "ask": ask,
        "mid": round(mid, 8),
        "iv": iv,
        "volume": _to_float(ticker.get("vol24h")),
        "open_interest": _to_float(oi.get("oi")),
        "greeks": {"delta": delta},  # OKX 原生 BS delta，normalize.py 會標 delta_source="provided"
    }


def convert_to_standard_schema(
    raw: dict,
    market: str = "CRYPTO",
    skip_zero_iv: bool = True,
    max_reasonable_iv: float | None = None,
    skip_zero_bid: bool = True,
) -> dict:
    """
    把 fetch_raw() 的回傳轉成本專案標準 input schema（純函數，不打網路）。
    以 opt-summary 為主表（有 markVol/greeks 的合約才有分析價值），
    用 instId 併入 tickers 的報價與 open-interest 的持倉量；過濾規則同 deribit.py。
    """
    if max_reasonable_iv is None:
        max_reasonable_iv = load_data_source_params()["okx"]["max_reasonable_iv"]

    tickers_by_id = {t["instId"]: t for t in raw["tickers"]}
    oi_by_id = {o["instId"]: o for o in raw["open_interest"]}

    latest_ts_ms = max(
        (int(s.get("ts") or 0) for s in raw["opt_summary"]), default=0
    )
    if latest_ts_ms:
        ts = datetime.fromtimestamp(latest_ts_ms / 1000.0, tz=timezone.utc)
    else:
        ts = datetime.now(tz=timezone.utc)
    timestamp = ts.strftime("%Y-%m-%dT%H:%M:%SZ")

    options = []
    for summary in raw["opt_summary"]:
        inst_id = summary.get("instId", "")
        try:
            opt = _convert_option(
                inst_id,
                summary,
                tickers_by_id.get(inst_id, {}),
                oi_by_id.get(inst_id, {}),
            )
        except ValueError:
            continue  # 代碼格式無法解析的合約直接跳過(防禦性處理)

        if skip_zero_bid and (
            opt["bid"] <= 0 or opt["ask"] <= 0 or opt["ask"] < opt["bid"]
        ):
            continue

        if skip_zero_iv and (opt["iv"] is None or opt["iv"] <= 0):
            continue

        if opt["iv"] is not None and opt["iv"] > max_reasonable_iv:
            continue

        options.append(opt)

    index_price = raw.get("index_price")
    if not isinstance(index_price, (int, float)) or isinstance(index_price, bool) or index_price <= 0:
        raise ValueError("OKX index price is unavailable; no close-price fallback is allowed")
    return {
        "symbol": raw["currency"],
        "market": market,
        "underlying_price": index_price,
        "timestamp": timestamp,
        "options": options,
        "source_metadata": {
            "provider": "OKX public index ticker",
            "analysis_price": {
                "value": index_price,
                "source_field": "index_ticker.idxPx",
                "kind": "index_quote",
                "timestamp": timestamp,
                "is_fallback": False,
                "intraday_eligible": True,
                "label": "OKX 現貨指數價",
            },
        },
    }


def fetch_and_convert(currency: str, market: str = "CRYPTO") -> dict:
    """一步到位：抓資料 + 轉換成本專案標準 schema"""
    raw = fetch_raw(currency)
    return convert_to_standard_schema(raw, market)


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    currency = sys.argv[1] if len(sys.argv) > 1 else "BTC"
    standardized = fetch_and_convert(currency)
    print(json.dumps(standardized, indent=2, ensure_ascii=False))
