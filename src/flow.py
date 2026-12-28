"""
flow.py
-------
資金流分析：吃標準 trade schema（data_sources/*_trades.py 的輸出），
回答「誰在主動買、買什麼、是不是大宗」。

這是智能層五假設判別（保險 vs 知情押注 vs 移倉…）的關鍵數據來源：
- taker 方向（side）分辨「主動掃買」與「被動掛單被打」——書本快照給不了
- block 標記分辨機構協商單與散單
- 逐筆 index_price 讓每筆成交都能算自己的 moneyness（快照只有一個現價）

只認標準 trade schema、不認識任何交易所格式（同 cross_check.py 的隔離原則）。
所有函數皆純函數。
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from moneyness import classify_moneyness_zone

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def load_flow_params() -> dict:
    with open(CONFIG_DIR / "flow_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


def _moneyness_zone(trade: dict, deep_otm_threshold: float) -> str:
    """逐筆用成交當下的 index_price 判斷 moneyness zone（與 normalize.py 同一套定義）"""
    idx = trade.get("index_price")
    if not idx:
        return "UNKNOWN"
    return classify_moneyness_zone(
        trade["type"], trade["strike"], idx, deep_otm_threshold=deep_otm_threshold
    )


def _fmt_ts(ms: float) -> str:
    if not ms:
        return "?"
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def aggregate_flow(trades: list, params: dict | None = None) -> dict:
    """
    主入口：逐筆成交 -> 資金流報告。
    net_taker_volume = 主動買量 − 主動賣量（正 = 買方主動、追價掃貨）。
    """
    if params is None:
        params = load_flow_params()
    deep_otm = params.get("deep_otm_moneyness", 0.20)
    top_n = params.get("top_contracts", 10)

    if not trades:
        return {"trade_count": 0, "description": "無成交記錄。"}

    timestamps = [t["timestamp"] for t in trades if t.get("timestamp")]
    window = {"from": _fmt_ts(min(timestamps)), "to": _fmt_ts(max(timestamps))} if timestamps else None

    totals = {"buy_volume": 0.0, "sell_volume": 0.0, "block_volume": 0.0,
              "block_count": 0, "liquidation_count": 0, "sweep_volume": 0.0}
    sweep_ids: set = set()  # 掃單以「簇」計數（一組跨所掃單 = 多筆成交）
    by_contract: dict = {}
    tail = {"left": {"net": 0.0, "buy": 0.0, "block": 0.0},   # 遠虛值 Put
            "right": {"net": 0.0, "buy": 0.0, "block": 0.0}}  # 遠虛值 Call

    for t in trades:
        amount = t["amount"]
        signed = amount if t["side"] == "buy" else -amount
        totals["buy_volume" if t["side"] == "buy" else "sell_volume"] += amount
        if t.get("block"):
            totals["block_volume"] += amount
            totals["block_count"] += 1
        if t.get("liquidation"):
            totals["liquidation_count"] += 1
        if t.get("sweep"):
            totals["sweep_volume"] += amount
            sweep_ids.add(t.get("sweep_id") or f"_anon{len(sweep_ids)}")

        key = (t["expiration"], t["strike"], t["type"])
        c = by_contract.setdefault(key, {
            "expiration": t["expiration"], "strike": t["strike"], "type": t["type"],
            "net_taker_volume": 0.0, "buy_volume": 0.0, "sell_volume": 0.0,
            "block_volume": 0.0, "sweep_volume": 0.0, "trade_count": 0,
            "vwap_iv_num": 0.0, "vwap_iv_den": 0.0,
            "zone": _moneyness_zone(t, deep_otm),
        })
        c["net_taker_volume"] += signed
        c["buy_volume" if t["side"] == "buy" else "sell_volume"] += amount
        c["trade_count"] += 1
        if t.get("block"):
            c["block_volume"] += amount
        if t.get("sweep"):
            c["sweep_volume"] += amount
        if t.get("iv"):
            c["vwap_iv_num"] += t["iv"] * amount
            c["vwap_iv_den"] += amount

        zone = _moneyness_zone(t, deep_otm)
        if zone == "DEEP_OTM":
            side_key = "left" if t["type"] == "put" else "right"
            tail[side_key]["net"] += signed
            if t["side"] == "buy":
                tail[side_key]["buy"] += amount
            if t.get("block"):
                tail[side_key]["block"] += amount

    rows = []
    for c in by_contract.values():
        c["vwap_iv"] = round(c["vwap_iv_num"] / c["vwap_iv_den"], 4) if c["vwap_iv_den"] else None
        del c["vwap_iv_num"], c["vwap_iv_den"]
        for k in ("net_taker_volume", "buy_volume", "sell_volume", "block_volume", "sweep_volume"):
            c[k] = round(c[k], 2)
        rows.append(c)

    top_buys = sorted(
        (c for c in rows if c["net_taker_volume"] > 0),
        key=lambda c: -c["net_taker_volume"],
    )[:top_n]
    top_sells = sorted(
        (c for c in rows if c["net_taker_volume"] < 0),
        key=lambda c: c["net_taker_volume"],
    )[:top_n]

    net_total = totals["buy_volume"] - totals["sell_volume"]
    span = f"{window['from']} ~ {window['to']}" if window else "時間不可用"
    parts = [
        f"視窗內 {len(trades)} 筆成交（{span}），"
        f"taker 淨方向 {'買' if net_total >= 0 else '賣'}方主動 {abs(net_total):,.1f} 張"
        f"（大宗 {totals['block_count']} 筆 / {totals['block_volume']:,.1f} 張）"
    ]
    if tail["left"]["net"] > 0:
        block_note = f"，其中大宗 {tail['left']['block']:,.1f} 張" if tail["left"]["block"] else ""
        parts.append(f"遠虛值 Put 淨主動買入 {tail['left']['net']:,.1f} 張{block_note}——下跌保護的主動需求")
    elif tail["left"]["net"] < 0:
        parts.append(f"遠虛值 Put 淨主動賣出 {abs(tail['left']['net']):,.1f} 張——有人在賣出下跌保護收權利金")
    if tail["right"]["net"] > 0:
        parts.append(f"遠虛值 Call 淨主動買入 {tail['right']['net']:,.1f} 張——上漲投機的主動需求")
    if sweep_ids:
        parts.append(
            f"偵測到 {len(sweep_ids)} 組跨所掃單（sweep）共 {totals['sweep_volume']:,.1f} 張"
            "——代表急速跨所吃單；是否屬知情交易仍需成交方向與後續價格驗證")
    if totals["liquidation_count"]:
        parts.append(f"含 {totals['liquidation_count']} 筆強平單")

    return {
        "trade_count": len(trades),
        "window": window,
        "totals": {**{k: round(v, 2) if isinstance(v, float) else v for k, v in totals.items()},
                   "sweep_count": len(sweep_ids)},
        "net_taker_volume": round(net_total, 2),
        "tail_flow": {
            "left_tail_deep_otm_put": {k: round(v, 2) for k, v in tail["left"].items()},
            "right_tail_deep_otm_call": {k: round(v, 2) for k, v in tail["right"].items()},
        },
        "top_net_buys": top_buys,
        "top_net_sells": top_sells,
        "description": "；".join(parts) + "。",
    }


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from data_sources.deribit_trades import fetch_and_convert

    currency = sys.argv[1] if len(sys.argv) > 1 else "BTC"
    trades = fetch_and_convert(currency)
    print(json.dumps(aggregate_flow(trades), indent=2, ensure_ascii=False))
