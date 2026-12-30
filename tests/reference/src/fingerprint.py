"""
fingerprint.py
--------------
結構指紋層:把一份完整分析結果壓縮成一個固定維度的「市場結構狀態向量」,
用來做兩件事(皆為 Wave 適配的核心能力):

1. 歷史相似度(find_similar):在同一標的的快照序列裡,找出與當前結構最相似的
   歷史時點——Wave「Historical Mapping」的數據基礎。相似度用 z-score 標準化後的
   歐氏距離(每個特徵先以自身歷史的均值/標準差歸一,避免量綱互相壓制)。
2. 相對自身歷史的分位數(historical_context):把「ATM IV 43%」翻譯成
   「位於該標的自身歷史的第 92 百分位」——跨市場比較的正確姿勢
   (不同市場的 IV 絕對水位不可直接比,分位數可以)。

誠實原則(沿用 timeseries 的設計):快照不足時明說 insufficient,回 null,
不編相似度、不編分位數。相似度輸出只陳述「哪些歷史時點結構相似」,
不推論「所以接下來會怎樣」——後者需要回測框架,現階段不做。

特徵取自結果 JSON 的既有區塊,全部純函數;快照 I/O 沿用
snapshots/<時間戳>/<SYMBOL>.json 格式(與 --snapshot / --scan 互通)。
"""

import json
import math
import re
from pathlib import Path

_SAFE_SYMBOL = re.compile(r"^[A-Za-z0-9._-]+$")

_TAIL_LEVEL_CODE = {"normal": 0, "elevated": 1, "high": 2}

# 指紋特徵的固定順序(新增特徵往後加,不要重排,快照間比對依賴名稱對齊)
FEATURE_NAMES = [
    "atm_iv_near",          # 近月 ATM IV
    "term_slope",           # 期限結構斜率(遠月 avg_iv - 近月 avg_iv;負值 = backwardation)
    "put_skew_near",        # 近月 put skew
    "call_skew_near",       # 近月 call skew
    "fat_tail_near",        # 近月肥尾分數
    "left_tail_score_max",  # 全到期日最大左尾分數
    "right_tail_score_max", # 全到期日最大右尾分數
    "pcr_volume",           # Put/Call 成交量比
    "pcr_oi",               # Put/Call 持倉比
    "gex_sign",             # dealer gamma 正負(+1/-1)
    "gamma_flip_distance",  # gamma flip 相對現價距離(flip/spot - 1)
    "signals_total",        # 訊號總數
    "signals_left_tail",    # 左尾訊號數
    "signals_right_tail",   # 右尾訊號數
    "tail_risk_level",      # summary.tail_risk 編碼(0/1/2)
    # V2 additions are append-only so V1 snapshots remain comparable.
    "rr25_30d",
    "bf25_30d",
    "ncp_session",
    "npp_session",
    "forward_long_oi",
]


# ---------------------------------------------------------------------------
# 特徵抽取(純函數)
# ---------------------------------------------------------------------------

def extract_features(result: dict) -> dict:
    """從完整分析結果抽指紋特徵。缺的區塊對應特徵為 None(不編造)。"""
    metrics = result.get("metrics", {})
    exposure = result.get("exposure", {})
    signals = result.get("signals", [])
    summary = result.get("summary", {})

    ts = metrics.get("implied_volatility_term_structure") or []
    skews = metrics.get("skew_by_expiration") or []
    tail_activity = (
        metrics.get("tail_activity_by_expiration")
        or metrics.get("kurtosis_by_expiration")
        or []
    )

    atm_iv_near = ts[0].get("atm_iv") if ts else None
    term_slope = None
    valid_ts = [t for t in ts if t.get("avg_iv") is not None]
    if len(valid_ts) >= 2:
        term_slope = round(valid_ts[-1]["avg_iv"] - valid_ts[0]["avg_iv"], 6)

    total_gex = exposure.get("total_gex_usd_per_pct")
    flip = exposure.get("gamma_flip_level")
    spot = result.get("underlying_price")

    left_scores = [
        row["left_tail_risk_score"] for row in tail_activity
        if row.get("left_tail_risk_score") is not None
    ]
    right_scores = [
        row["right_tail_risk_score"] for row in tail_activity
        if row.get("right_tail_risk_score") is not None
    ]

    tail_level_code = _TAIL_LEVEL_CODE.get(summary.get("tail_risk"))
    intelligence = result.get("options_intelligence") or {}
    skew30 = intelligence.get("skew", {}).get("constant_maturity", {}).get("30", {})
    flow_session = intelligence.get("premium_flow", {}).get("classifier_side", {}).get("session", {})
    forward_total = intelligence.get("forward_options", {}).get("long_dated", {}).get("total", {})
    return {
        "atm_iv_near": atm_iv_near,
        "term_slope": term_slope,
        "put_skew_near": skews[0].get("put_skew") if skews else None,
        "call_skew_near": skews[0].get("call_skew") if skews else None,
        "fat_tail_near": (
            tail_activity[0].get("fat_tail_score") if tail_activity else None
        ),
        "left_tail_score_max": max(left_scores) if left_scores else None,
        "right_tail_score_max": max(right_scores) if right_scores else None,
        "pcr_volume": metrics.get("put_call_volume_ratio"),
        "pcr_oi": metrics.get("put_call_open_interest_ratio"),
        "gex_sign": (1.0 if total_gex > 0 else -1.0) if total_gex else None,
        "gamma_flip_distance": round(flip / spot - 1, 6) if (flip and spot) else None,
        "signals_total": float(len(signals)),
        "signals_left_tail": float(sum(1 for s in signals if s.get("side") == "left_tail")),
        "signals_right_tail": float(sum(1 for s in signals if s.get("side") == "right_tail")),
        "tail_risk_level": float(tail_level_code) if tail_level_code is not None else None,
        "rr25_30d": skew30.get("rr25"),
        "bf25_30d": skew30.get("bf25"),
        "ncp_session": flow_session.get("ncp_usd"),
        "npp_session": flow_session.get("npp_usd"),
        "forward_long_oi": forward_total.get("open_interest") if intelligence.get("forward_options") else None,
    }


def build_fingerprint(result: dict) -> dict:
    """單一結果 -> 指紋(含 instrument_id 命名空間與時間戳)"""
    market = result.get("market") or result.get("summary", {}).get("market") or "UNKNOWN"
    return {
        "schema_version": "options-fingerprint/2.0",
        "compatible_with": ["options-fingerprint/1.0"],
        "instrument_id": result.get("instrument_id") or f"{market}:{result.get('symbol')}",
        "as_of": result.get("timestamp"),
        "features": extract_features(result),
    }


# ---------------------------------------------------------------------------
# 快照歷史載入
# ---------------------------------------------------------------------------

def load_history(symbol: str, snapshots_dir: Path) -> list:
    """讀取該標的全部快照的指紋,依快照時間排序。壞檔案跳過(防禦性)。"""
    if not _SAFE_SYMBOL.match(symbol):
        raise ValueError(f"symbol 含有不允許的字元: {symbol}")

    history: list = []
    root = Path(snapshots_dir)
    if not root.is_dir():
        return history
    for run_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        path = run_dir / f"{symbol}.json"
        if not path.is_file():
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                result = json.load(f)
        except (json.JSONDecodeError, OSError):
            continue
        history.append({"snapshot": run_dir.name, **build_fingerprint(result)})
    return history


# ---------------------------------------------------------------------------
# 相似度與分位數(純函數)
# ---------------------------------------------------------------------------

def _feature_stats(rows: list) -> dict:
    """逐特徵算歷史均值/標準差(只用非 None 值;樣本 <2 或 std=0 的特徵不參與距離)"""
    stats = {}
    for name in FEATURE_NAMES:
        values = [r["features"].get(name) for r in rows if r["features"].get(name) is not None]
        if len(values) < 2:
            continue
        mean = sum(values) / len(values)
        var = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
        std = math.sqrt(var)
        if std > 0:
            stats[name] = (mean, std)
    return stats


def structure_distance(features_a: dict, features_b: dict, stats: dict) -> tuple:
    """兩個指紋的 z-score 標準化歐氏距離。回傳 (distance, 逐特徵貢獻由大到小)。
    只比兩邊都有值且歷史統計可用的特徵;無共同特徵回 (None, [])。"""
    contributions = []
    for name, (mean, std) in stats.items():
        va, vb = features_a.get(name), features_b.get(name)
        if va is None or vb is None:
            continue
        diff = (va - mean) / std - (vb - mean) / std
        contributions.append((name, diff * diff))
    if not contributions:
        return None, []
    distance = math.sqrt(sum(c for _, c in contributions) / len(contributions))
    contributions.sort(key=lambda kv: kv[1], reverse=True)
    return round(distance, 6), [name for name, _ in contributions[:3]]


def find_similar(symbol: str, snapshots_dir: Path, top_n: int = 5, min_history: int = 10) -> dict:
    """在快照序列裡找與最新快照結構最相似的歷史時點。
    快照不足 min_history 時誠實回報 insufficient,不硬算。"""
    history = load_history(symbol, snapshots_dir)
    if len(history) < min_history:
        return {
            "status": "insufficient_history",
            "n_snapshots": len(history),
            "min_required": min_history,
            "matches": [],
            "note": f"快照僅 {len(history)} 個(需 {min_history}+),請先以排程每日累積(scheduler.py)。",
        }

    current, past = history[-1], history[:-1]
    stats = _feature_stats(history)
    matches = []
    for row in past:
        distance, top_features = structure_distance(current["features"], row["features"], stats)
        if distance is None:
            continue
        matches.append({
            "snapshot": row["snapshot"],
            "as_of": row["as_of"],
            "distance": distance,
            "most_divergent_features": top_features,
        })
    matches.sort(key=lambda m: m["distance"])

    return {
        "status": "ok",
        "n_snapshots": len(history),
        "current": current,
        "matches": matches[:top_n],
        "note": "相似度只陳述結構接近的歷史時點,不構成後市推論;特徵以自身歷史 z-score 歸一。",
    }


def historical_context(symbol: str, snapshots_dir: Path, min_history: int = 5) -> dict:
    """最新快照各特徵相對自身歷史的分位數(0~1)。歷史不足回 insufficient。"""
    history = load_history(symbol, snapshots_dir)
    if len(history) < min_history:
        return {
            "status": "insufficient_history",
            "n_snapshots": len(history),
            "min_required": min_history,
            "percentiles": {},
        }

    current = history[-1]["features"]
    percentiles = {}
    for name in FEATURE_NAMES:
        cur = current.get(name)
        values = [r["features"].get(name) for r in history if r["features"].get(name) is not None]
        if cur is None or len(values) < min_history:
            continue
        percentiles[name] = {
            "value": cur,
            "percentile": round(sum(1 for v in values if v <= cur) / len(values), 4),
            "n": len(values),
        }

    return {"status": "ok", "n_snapshots": len(history), "percentiles": percentiles}
