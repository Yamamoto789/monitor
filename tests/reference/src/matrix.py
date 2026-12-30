"""
matrix.py
---------
第三階段：把 normalize.py / metrics.py 算好的指標，reshape 成 Expiration x Strike 的二維矩陣

職責：
- 純粹做資料重塑，不重新計算任何指標
- rows = expiration，columns = strike
- 同一 expiration + strike 通常同時有 call 與 put，故每個 cell 存 {"call": ..., "put": ...}
- tail_risk_score：metrics.compute_tail_activity_by_expiration() 算出的是「整個到期日、整側
  (put/call)」的聚合分數，不是逐檔合約算的。這裡把該分數廣播到該到期日中屬於
  DEEP_OTM 的對應方向合約上（put 對應 left_tail_risk_score，call 對應
  right_tail_risk_score），非 DEEP_OTM 的合約則為 null
- abnormal_activity_score：由尚未開發的 signals.py 產生（逐檔合約計算）。
  matrix.py 不硬依賴 signals.py，若未傳入 abnormal_scores 則該值全部為 null，
  待 signals.py 完成後由 main.py 把訊號傳進來即可
"""

import json
from pathlib import Path


def _empty_matrix(options: list) -> dict:
    matrix: dict = {}
    for opt in options:
        expiration = opt["expiration"]
        strike = str(opt["strike"])
        matrix.setdefault(expiration, {}).setdefault(strike, {"call": None, "put": None})
    return matrix


def build_value_matrix(options: list, value_key: str) -> dict:
    """通用 reshape：把每檔合約的某個既有欄位(iv/open_interest/volume)攤成矩陣"""
    matrix = _empty_matrix(options)
    for opt in options:
        expiration = opt["expiration"]
        strike = str(opt["strike"])
        matrix[expiration][strike][opt["type"]] = opt.get(value_key)
    return matrix


def build_relative_spread_matrix(options: list) -> dict:
    """Current quote width only; historical deterioration belongs to timeseries."""
    matrix = _empty_matrix(options)
    for opt in options:
        bid, ask, mid = opt.get("bid"), opt.get("ask"), opt.get("mid")
        value = None
        if (
            isinstance(bid, (int, float))
            and isinstance(ask, (int, float))
            and isinstance(mid, (int, float))
            and bid > 0 and ask >= bid and mid > 0
        ):
            value = (ask - bid) / mid
        matrix[opt["expiration"]][str(opt["strike"])][opt["type"]] = value
    return matrix


def build_tail_risk_score_matrix(options: list, tail_activity_by_expiration: list) -> dict:
    """把 metrics.py 算出的到期日聚合尾部風險分數，廣播到該到期日的 DEEP_OTM 合約上"""
    score_lookup = {
        k["expiration"]: {"put": k["left_tail_risk_score"], "call": k["right_tail_risk_score"]}
        for k in tail_activity_by_expiration
    }

    matrix = _empty_matrix(options)
    for opt in options:
        if opt.get("moneyness_zone") != "DEEP_OTM":
            continue
        expiration = opt["expiration"]
        strike = str(opt["strike"])
        opt_type = opt["type"]
        matrix[expiration][strike][opt_type] = score_lookup.get(expiration, {}).get(opt_type)
    return matrix


def build_abnormal_activity_score_matrix(options: list, abnormal_scores: list | None = None) -> dict:
    """
    abnormal_scores: signals.py 未來產生的逐檔合約分數，格式為
        [{"expiration": ..., "strike": ..., "type": ..., "score": ...}, ...]
    signals.py 尚未開發完成前傳 None，所有 cell 回傳 null
    """
    matrix = _empty_matrix(options)
    if not abnormal_scores:
        return matrix

    for entry in abnormal_scores:
        expiration = entry["expiration"]
        strike = str(entry["strike"])
        opt_type = entry["type"]
        matrix.setdefault(expiration, {}).setdefault(strike, {"call": None, "put": None})
        matrix[expiration][strike][opt_type] = entry["score"]
    return matrix


def build_matrix(normalized_data: dict, tail_activity_by_expiration: list,
                 abnormal_scores: list | None = None) -> dict:
    """Reshape normalized data and the expiration-level tail activity proxy."""
    options = normalized_data["options"]
    return {
        "rows": "expiration",
        "columns": "strike",
        "values": {
            "iv": build_value_matrix(options, "iv"),
            "open_interest": build_value_matrix(options, "open_interest"),
            "volume": build_value_matrix(options, "volume"),
            "relative_spread_width": build_relative_spread_matrix(options),
            "tail_risk_score": build_tail_risk_score_matrix(
                options, tail_activity_by_expiration
            ),
            "abnormal_activity_score": build_abnormal_activity_score_matrix(options, abnormal_scores),
        },
    }


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from normalize import normalize_options_chain
    from metrics import compute_tail_activity_by_expiration

    input_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
        __file__).resolve().parent.parent / "examples" / "scene_normal.json"

    with open(input_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    normalized = normalize_options_chain(raw)
    tail_activity = compute_tail_activity_by_expiration(normalized["options"])
    result = build_matrix(normalized, tail_activity)
    print(json.dumps(result, indent=2, ensure_ascii=False))
