"""
signals.py
----------
第四階段：依 config/scoring_weights.json 的權重，逐檔合約計算 Abnormal Activity Score，
並篩出達到門檻的訊號（含中文原因說明）

職責：
1. 對每檔合約算 5 個原始指標：
   - iv_deviation：IV 偏離同期限、同類型二次 smile 基線的殘差
   - deep_otm_surge：僅 DEEP_OTM 合約才計算的 Volume/OI 比值（其餘合約視為 0）
   - volume_oi_ratio：當日成交量 / 未平倉量
   - relative_spread_width：(ask-bid)/mid 當前相對買賣價差寬度
   - volume_concentration：該合約成交量佔同組總成交量的比例
2. 每個原始指標同時通過「同儕 z-score」與「絕對經濟幅度」門檻，
   避免尺度不變的 z-score 把溫和偏離打成嚴重異常
3. 依 config 權重加權加總成 0~100 分的 weighted_score
4. weighted_score >= 70 -> high；40~70 -> medium；< 40 -> 不輸出訊號
5. 通過門檻的合約依「到期日 + 類型」分組，彙整成 strike_zone 訊號並附中文 description

設計原則：
- 不依賴檔案 I/O 的純函數，方便單元測試
- 權重/門檻皆讀自 config/scoring_weights.json，不寫死在邏輯裡
- compute_abnormal_activity_scores() 回傳的逐檔分數格式，直接相容
  matrix.build_abnormal_activity_score_matrix() 需要的輸入格式
"""

import json
import math
from pathlib import Path
from statistics import mean


CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"

_ZONE_LABEL = {"DEEP_OTM": "遠虛值", "OTM": "價外", "ATM": "價平", "ITM": "價內"}
_FACTOR_LABEL = {
    "iv_deviation": "IV 異常偏離",
    "deep_otm_surge": "遠虛值 Volume/OI 突增",
    "volume_oi_ratio": "當日成交量遠高於持倉量",
    "relative_spread_width": "當前相對買賣價差偏寬",
    "volume_concentration": "成交量集中度過高",
}
_COMPONENT_KEYS = list(_FACTOR_LABEL.keys())

# 訊號分類法（依 PRD 反饋定案）：主導觸發因子 -> 類別。
# 這是分類學不是可調參數，故放模組常數而非 config。
# DEEP_OTM 合約無論主導因子為何，一律歸 tail_risk（遠虛值異動的本質就是尾部佈局）。
_FACTOR_CATEGORY = {
    "iv_deviation": "volatility",
    "deep_otm_surge": "tail_risk",
    "volume_oi_ratio": "directional",
    "volume_concentration": "directional",
    "relative_spread_width": "liquidity",
}
CATEGORY_LABEL = {
    "tail_risk": "尾部風險",
    "volatility": "波動率",
    "directional": "方向性資金流",
    "liquidity": "流動性",
}


def load_scoring_weights() -> dict:
    with open(CONFIG_DIR / "scoring_weights.json", "r", encoding="utf-8") as f:
        return json.load(f)


def _group_by_expiration_type(options: list) -> dict:
    groups: dict = {}
    for opt in options:
        key = (opt["expiration"], opt["type"])
        groups.setdefault(key, []).append(opt)
    return groups


# ---------------------------------------------------------------------------
# 原始指標
# ---------------------------------------------------------------------------

def _smile_coordinate(option: dict) -> float | None:
    moneyness = option.get("moneyness")
    if not isinstance(moneyness, (int, float)) or moneyness <= 0:
        return None
    return math.log(moneyness)


def _solve_three_by_three(matrix: list[list[float]], vector: list[float]) -> list[float] | None:
    augmented = [list(row) + [value] for row, value in zip(matrix, vector)]
    for column in range(3):
        pivot = max(range(column, 3), key=lambda row: abs(augmented[row][column]))
        if abs(augmented[pivot][column]) < 1e-12:
            return None
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        divisor = augmented[column][column]
        augmented[column] = [value / divisor for value in augmented[column]]
        for row in range(3):
            if row == column:
                continue
            factor = augmented[row][column]
            augmented[row] = [
                value - factor * pivot_value
                for value, pivot_value in zip(augmented[row], augmented[column])
            ]
    return [augmented[row][3] for row in range(3)]


def _quadratic_smile_baseline(opt: dict, peers: list) -> float | None:
    """Leave-one-out quadratic IV smile in log-moneyness space."""
    target = _smile_coordinate(opt)
    if target is None:
        return None
    points = []
    for peer in peers:
        if peer is opt or peer.get("iv") is None:
            continue
        coordinate = _smile_coordinate(peer)
        if coordinate is not None:
            points.append((coordinate, float(peer["iv"])))
    if len(points) < 4 or len({round(x, 12) for x, _ in points}) < 3:
        return None

    sums = [sum(x ** power for x, _ in points) for power in range(5)]
    targets = [sum((x ** power) * y for x, y in points) for power in range(3)]
    coefficients = _solve_three_by_three(
        [
            [sums[0], sums[1], sums[2]],
            [sums[1], sums[2], sums[3]],
            [sums[2], sums[3], sums[4]],
        ],
        targets,
    )
    if coefficients is None:
        return None
    expected = coefficients[0] + coefficients[1] * target + coefficients[2] * target * target
    return expected if math.isfinite(expected) and expected > 0 else None


def _raw_iv_deviation(opt: dict, peers: list) -> float:
    expected = _quadratic_smile_baseline(opt, peers)
    if expected is None or opt.get("iv") is None:
        return 0.0
    return abs(float(opt["iv"]) - expected)


def _volume_oi_ratio(opt: dict) -> float:
    oi = opt.get("open_interest") or 0
    vol = opt.get("volume") or 0
    return (vol / oi) if oi > 0 else 0.0


def _raw_deep_otm_surge(opt: dict) -> float:
    if opt.get("moneyness_zone") != "DEEP_OTM":
        return 0.0
    return _volume_oi_ratio(opt)


def _raw_relative_spread_width(opt: dict) -> float:
    bid, ask, mid = opt.get("bid"), opt.get("ask"), opt.get("mid")
    if (
        not isinstance(bid, (int, float))
        or not isinstance(ask, (int, float))
        or not isinstance(mid, (int, float))
        or bid <= 0
        or ask <= 0
        or ask < bid
        or mid <= 0
    ):
        return 0.0
    return (ask - bid) / mid


def _raw_volume_concentration(opt: dict, peers: list) -> float:
    total_volume = sum(o.get("volume") or 0 for o in peers)
    if total_volume <= 0:
        return 0.0
    return (opt.get("volume") or 0) / total_volume


def _raw_components(opt: dict, peers: list) -> dict:
    return {
        "iv_deviation": _raw_iv_deviation(opt, peers),
        "deep_otm_surge": _raw_deep_otm_surge(opt),
        "volume_oi_ratio": _volume_oi_ratio(opt),
        "relative_spread_width": _raw_relative_spread_width(opt),
        "volume_concentration": _raw_volume_concentration(opt, peers),
    }


# ---------------------------------------------------------------------------
# z-score 正規化
# ---------------------------------------------------------------------------

def _zscore_scores(raw_values: list, z_cap: float) -> list:
    """
    把同組內一組原始數值轉成 0~1 的相對分數，用 z-score(標準化分數)而非排名。
    原因：排名(percentile rank)只看順序不看幅度，樣本數少時(深度價外合約常只有1~2檔)
    唯一有差異的那個一定排名最高、自動滿分——不論它的偏離幅度是溫和的正常skew
    還是誇張的異常skew，都會被打成滿分，造成誤判。
    z-score 衡量的是「偏離同儕平均值多少個標準差」，能反映偏離的實際幅度大小；
    除以 z_cap 並截斷到 0~1，負值(低於同儕平均)視為 0，因為這裡只關心「異常偏高」的方向。
    """
    n = len(raw_values)
    if n <= 1:
        return [0.0] * n

    avg = mean(raw_values)
    variance = mean([(v - avg) ** 2 for v in raw_values])
    stdev = variance ** 0.5
    if stdev == 0:
        return [0.0] * n

    scores = []
    for v in raw_values:
        z = (v - avg) / stdev
        scores.append(max(0.0, min(z / z_cap, 1.0)))
    return scores


def _absolute_magnitude_scores(raw_values: list, scale: dict) -> list:
    floor = float(scale["floor"])
    full = float(scale["full"])
    if full <= floor:
        raise ValueError("absolute magnitude full threshold must exceed floor")
    return [
        max(0.0, min((value - floor) / (full - floor), 1.0))
        for value in raw_values
    ]


def _hybrid_scores(raw_values: list, z_cap: float, scale: dict) -> list:
    """Require both relative surprise and economically meaningful magnitude."""
    relative = _zscore_scores(raw_values, z_cap)
    absolute = _absolute_magnitude_scores(raw_values, scale)
    return [min(rel, magnitude) for rel, magnitude in zip(relative, absolute)]


# ---------------------------------------------------------------------------
# Abnormal Activity Score
# ---------------------------------------------------------------------------

def _confidence_factor(n: int, min_confidence_peers: int) -> float:
    """同組合約數(n)越少，比較基準越不可靠，用此係數把分量分數打折；達門檻則不打折"""
    if min_confidence_peers <= 1:
        return 1.0
    return max(0.0, min(1.0, (n - 1) / (min_confidence_peers - 1)))


def compute_abnormal_activity_scores(
    options: list,
    weights: dict | None = None,
    z_score_cap: float | None = None,
    min_confidence_peers: int | None = None,
    absolute_scales: dict | None = None,
) -> list:
    """逐檔合約計算 Abnormal Activity Score，回傳格式相容 matrix.py 的 abnormal_scores 輸入"""
    if (
        weights is None
        or z_score_cap is None
        or min_confidence_peers is None
        or absolute_scales is None
    ):
        scoring_config = load_scoring_weights()
        weights = weights or scoring_config["abnormal_activity_weights"]
        norm_cfg = scoring_config["normalization_method"]
        z_score_cap = z_score_cap or norm_cfg["z_score_cap"]
        min_confidence_peers = min_confidence_peers or norm_cfg["min_confidence_peers"]
        absolute_scales = absolute_scales or norm_cfg["absolute_magnitude"]

    groups = _group_by_expiration_type(options)

    raw_by_key = {}
    for (_expiration, _opt_type), peers in groups.items():
        for opt in peers:
            key = (opt["expiration"], opt["strike"], opt["type"])
            raw_by_key[key] = _raw_components(opt, peers)

    results = []
    for (expiration, opt_type), peers in groups.items():
        confidence = _confidence_factor(len(peers), min_confidence_peers)
        normalized = {
            k: _hybrid_scores(
                [raw_by_key[(o["expiration"], o["strike"], o["type"])][k] for o in peers],
                z_score_cap,
                absolute_scales[k],
            )
            for k in _COMPONENT_KEYS
        }

        for idx, opt in enumerate(peers):
            components = {k: normalized[k][idx] * confidence for k in _COMPONENT_KEYS}
            weighted_score = sum(components[k] * weights[k] for k in _COMPONENT_KEYS)

            results.append({
                "expiration": expiration,
                "strike": opt["strike"],
                "type": opt_type,
                "moneyness_zone": opt.get("moneyness_zone"),
                "score": round(weighted_score, 2),
                "components": {k: round(v, 4) for k, v in components.items()},
                "peer_count": len(peers),
            })
    return results


def _severity(score: float, thresholds: dict) -> str | None:
    if score >= thresholds["high"]:
        return "high"
    if score >= thresholds["medium"]:
        return "medium"
    return None


def _build_signal_description(top_contract: dict, strike_zone: str, category: str) -> str:
    expiration = top_contract["expiration"]
    opt_type = top_contract["type"]
    zone_label = _ZONE_LABEL.get(top_contract["moneyness_zone"], "")
    side_label = "Put" if opt_type == "put" else "Call"
    top_factors = sorted(top_contract["components"].items(), key=lambda kv: kv[1], reverse=True)[:2]
    factor_desc = "和".join(_FACTOR_LABEL[k] for k, _ in top_factors)
    prefix = (
        f"{expiration} 到期、履約價 {strike_zone} 區間的{zone_label} {side_label} "
        f"出現{factor_desc}異常上升"
    )
    if category == "tail_risk":
        tail_label = "左尾（下跌）" if opt_type == "put" else "右尾（上漲）"
        return f"{prefix}，{tail_label}活動升高；是否為避險或方向押注仍需逐筆成交方向驗證"
    if category == "volatility":
        return f"{prefix}，顯示該區波動率定價偏離同類合約；不直接代表價格方向"
    if category == "liquidity":
        return f"{prefix}，顯示該區報價流動性較弱；不代表已有方向性資金進場"
    return f"{prefix}，顯示成交／持倉活動異常；僅憑快照無法判斷主動買賣方向"


def _cluster_by_strike_gap(contracts: list, max_gap_pct: float) -> list:
    """
    把同組合約依履約價排序後，依相鄰間距切成多個群集。
    相鄰兩檔的相對間距超過 max_gap_pct 就視為不連續，開新的群集——避免稀疏的
    長天期期權鏈裡零星幾檔觸發訊號時，被硬湊成一個橫跨整條鏈的 strike_zone。
    """
    sorted_contracts = sorted(contracts, key=lambda c: c["strike"])
    clusters = [[sorted_contracts[0]]]
    for prev, curr in zip(sorted_contracts, sorted_contracts[1:]):
        gap_pct = (curr["strike"] - prev["strike"]) / prev["strike"] if prev["strike"] else float("inf")
        if gap_pct > max_gap_pct:
            clusters.append([])
        clusters[-1].append(curr)
    return clusters


def generate_signals(
    options: list, scored_contracts: list | None = None, scoring_config: dict | None = None
) -> list:
    """篩出達到門檻的合約，依「到期日+類型」分組，組內再依履約價鄰近程度分群，彙整成訊號"""
    scoring_config = scoring_config or load_scoring_weights()
    if scored_contracts is None:
        norm_cfg = scoring_config["normalization_method"]
        scored_contracts = compute_abnormal_activity_scores(
            options,
            scoring_config["abnormal_activity_weights"],
            norm_cfg["z_score_cap"],
            norm_cfg["min_confidence_peers"],
        )

    thresholds = scoring_config["severity_thresholds"]
    max_gap_pct = scoring_config["signal_grouping"]["max_strike_gap_pct"]
    severity_rank = {"high": 2, "medium": 1}

    flagged = []
    for c in scored_contracts:
        severity = _severity(c["score"], thresholds)
        if severity:
            flagged.append({**c, "severity": severity})

    groups: dict = {}
    for c in flagged:
        key = (c["expiration"], c["type"])
        groups.setdefault(key, []).append(c)

    signals = []
    for (expiration, _opt_type), contracts in groups.items():
        for cluster in _cluster_by_strike_gap(contracts, max_gap_pct):
            cluster_sorted_by_score = sorted(cluster, key=lambda c: c["score"], reverse=True)
            top_contract = cluster_sorted_by_score[0]
            overall_severity = max((c["severity"] for c in cluster), key=lambda s: severity_rank[s])

            strikes = sorted(c["strike"] for c in cluster)
            strike_zone = f"{strikes[0]}-{strikes[-1]}" if strikes[0] != strikes[-1] else str(strikes[0])

            signal_type = "tail_risk_change" if top_contract["moneyness_zone"] == "DEEP_OTM" else "abnormal_activity"

            # 結構化觸發因子：取 top_contract 分量分數 > 0 者，由高到低。
            # dashboard/智能層直接讀這裡，不再從中文描述反推
            triggers = [
                {"factor": k, "label": _FACTOR_LABEL[k], "score": round(v, 4)}
                for k, v in sorted(top_contract["components"].items(), key=lambda kv: kv[1], reverse=True)
                if v > 0
            ]
            dominant_factor = triggers[0]["factor"] if triggers else None
            if top_contract["moneyness_zone"] == "DEEP_OTM":
                category = "tail_risk"
            else:
                category = _FACTOR_CATEGORY.get(dominant_factor or "", "directional")

            signals.append({
                "type": signal_type,
                "category": category,
                "category_label": CATEGORY_LABEL[category],
                "side": (
                    "left_tail" if top_contract["type"] == "put" else "right_tail"
                ) if category == "tail_risk" else top_contract["type"],
                "option_type": top_contract["type"],
                "severity": overall_severity,
                "expiration": expiration,
                "strike_zone": strike_zone,
                "triggers": triggers,
                "description": _build_signal_description(top_contract, strike_zone, category),
            })

    signals.sort(key=lambda s: severity_rank[s["severity"]], reverse=True)
    return signals


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from normalize import normalize_options_chain

    input_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
        __file__).resolve().parent.parent / "examples" / "scene_normal.json"

    with open(input_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    normalized = normalize_options_chain(raw)
    scoring_config = load_scoring_weights()
    norm_cfg = scoring_config["normalization_method"]
    scored = compute_abnormal_activity_scores(
        normalized["options"],
        scoring_config["abnormal_activity_weights"],
        norm_cfg["z_score_cap"],
        norm_cfg["min_confidence_peers"],
    )
    signals = generate_signals(normalized["options"], scored, scoring_config)
    print(json.dumps({"scored_contracts": scored, "signals": signals}, indent=2, ensure_ascii=False))
