"""
src/data_sources/deribit_trades.py
----------------------------------
Deribit 逐筆成交 adapter：把 public/get_last_trades_by_currency 的原始成交記錄
轉成本專案標準的 trade schema，交給 src/flow.py 做資金流分析。

端點（公開、即時、免 API 金鑰）：
  https://www.deribit.com/api/v2/public/get_last_trades_by_currency
      ?currency={BTC|ETH}&kind=option&count=1000&sorting=desc

關鍵欄位（實測驗證 2026-07-06）：
- direction："buy"/"sell"，**taker（主動方）方向**——這是判別「主動買保護 vs 被動掛單
  被掃」的核心數據，book summary 快照給不了
- block_trade_id：僅大宗交易（場外協商後上報）才有此欄位，用於識別機構單
- liquidation：強平單標記（僅強平時出現）
- amount：成交量（幣本位張數）；price：權利金（幣本位）；iv：成交 IV（百分比數值）
- index_price：成交當下的現貨指數，用於計算該筆的 moneyness

標準 trade schema（flow.py 的輸入，資料源無關）：
  {expiration, strike, type, side, amount, price, iv, index_price,
   block(bool), liquidation(bool), timestamp(ms)}

職責分離同其他 adapter：fetch_raw() 只管 HTTP；convert_to_standard_trades() 純函數。
"""

import json
import urllib.request
from pathlib import Path

try:
    from data_sources.deribit import parse_instrument_name  # main.py / tests 的匯入路徑
except ImportError:  # 直接執行本檔（python src/data_sources/deribit_trades.py）時
    from deribit import parse_instrument_name

CONFIG_DIR = Path(__file__).resolve().parent.parent.parent / "config"

TRADES_ENDPOINT = (
    "https://www.deribit.com/api/v2/public/get_last_trades_by_currency"
    "?currency={currency}&kind=option&count={count}&sorting=desc"
)
_MAX_COUNT_PER_CALL = 1000  # Deribit 單次上限


def fetch_raw(currency: str, count: int = 1000, timeout: float = 15.0) -> dict:
    """打 Deribit 逐筆成交 API，回傳原始 dict（最多 1000 筆，最新在前）"""
    count = min(count, _MAX_COUNT_PER_CALL)
    url = TRADES_ENDPOINT.format(currency=currency.upper(), count=count)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def convert_to_standard_trades(raw: dict) -> list:
    """把原始成交記錄轉成標準 trade schema（純函數，不打網路）"""
    trades = []
    for t in raw["result"]["trades"]:
        try:
            parsed = parse_instrument_name(t["instrument_name"])
        except ValueError:
            continue  # 代碼格式無法解析的合約直接跳過(防禦性處理)

        iv = t.get("iv")
        trades.append({
            "expiration": parsed["expiration"],
            "strike": parsed["strike"],
            "type": parsed["type"],
            "side": t["direction"],  # taker 方向
            "amount": float(t.get("amount") or 0.0),
            "price": float(t.get("price") or 0.0),
            "iv": (iv / 100.0) if iv is not None else None,  # 百分比 -> 0~1
            "index_price": t.get("index_price"),
            "block": "block_trade_id" in t,
            "liquidation": bool(t.get("liquidation")),
            "timestamp": t.get("timestamp"),
        })
    return trades


def fetch_and_convert(currency: str, count: int = 1000) -> list:
    """一步到位：抓最近成交 + 轉標準 trade schema"""
    return convert_to_standard_trades(fetch_raw(currency, count))


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    currency = sys.argv[1] if len(sys.argv) > 1 else "BTC"
    print(json.dumps(fetch_and_convert(currency, count=20), indent=2, ensure_ascii=False))
