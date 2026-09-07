"""
src/data_sources/cross_check.py
-------------------------------
兩個資料源的交叉驗證：比對同一標的、同一 (expiration, strike, type) 合約在
兩個獨立資料源的 IV，量化背離程度，把關資料品質。

設計上刻意只吃「標準 input schema」（convert_to_standard_schema() 的輸出），
不認識任何交易所的原始格式——所以任兩個資料源的組合都能比（Deribit vs OKX、
未來 Cboe vs Tradier 也適用），符合 CLAUDE.md 的 adapter 隔離原則。

判讀邏輯：
- 兩家交易所各自獨立形成價格，同一合約的 mark IV 小幅差異是常態
  （流動性、費率結構、快照時間差都會造成），但大幅背離代表其中一邊
  資料異常（殘值、停牌、深度枯竭），這種合約的訊號不可信
- 整體 IV 平均絕對差若偏大，代表兩邊快照時間差過大或其中一源整體異常，
  此時整份分析結果都應該降低信心

門檻設定在 config/data_source_params.json 的 cross_check 區塊，不寫死。
"""

import json
from pathlib import Path
from statistics import mean, median


CONFIG_DIR = Path(__file__).resolve().parent.parent.parent / "config"


def load_cross_check_params() -> dict:
    with open(CONFIG_DIR / "data_source_params.json", "r", encoding="utf-8") as f:
        return json.load(f)["cross_check"]


def _contract_key(opt: dict) -> tuple:
    return (opt["expiration"], opt["strike"], opt["type"])


def cross_check_iv(
    primary: dict,
    secondary: dict,
    primary_name: str,
    secondary_name: str,
    max_abs_iv_diff: float = None,
    max_avg_abs_iv_diff: float = None,
) -> dict:
    """
    比對兩份標準 schema 資料的逐合約 IV（純函數，不打網路）。

    回傳報告 dict：
    - matched_contracts / primary_only / secondary_only：合約覆蓋情況
      （兩家交易所掛牌的到期日與履約價不完全相同，only 數量大是常態，不是錯誤）
    - avg_abs_iv_diff / median_abs_iv_diff / max_observed_abs_iv_diff：整體背離統計
    - outliers：背離超過 max_abs_iv_diff 門檻的合約清單（IV 由高到低排序）
    - consistency："ok"（整體平均差在門檻內）或 "degraded"（超過門檻，整份結果應降低信心）
    - description：中文解釋層（本專案驗收慣例，所有輸出區塊都要能被人讀懂）
    """
    params = None
    if max_abs_iv_diff is None or max_avg_abs_iv_diff is None:
        params = load_cross_check_params()
    if max_abs_iv_diff is None:
        max_abs_iv_diff = params["max_abs_iv_diff"]
    if max_avg_abs_iv_diff is None:
        max_avg_abs_iv_diff = params["max_avg_abs_iv_diff"]

    primary_by_key = {_contract_key(o): o for o in primary["options"] if o.get("iv") is not None}
    secondary_by_key = {_contract_key(o): o for o in secondary["options"] if o.get("iv") is not None}

    common_keys = primary_by_key.keys() & secondary_by_key.keys()

    diffs = []
    outliers = []
    for key in common_keys:
        p_iv = primary_by_key[key]["iv"]
        s_iv = secondary_by_key[key]["iv"]
        abs_diff = abs(p_iv - s_iv)
        diffs.append(abs_diff)
        if abs_diff > max_abs_iv_diff:
            expiration, strike, option_type = key
            outliers.append({
                "expiration": expiration,
                "strike": strike,
                "type": option_type,
                f"{primary_name}_iv": round(p_iv, 6),
                f"{secondary_name}_iv": round(s_iv, 6),
                "abs_iv_diff": round(abs_diff, 6),
            })

    outliers.sort(key=lambda o: -o["abs_iv_diff"])

    avg_diff = mean(diffs) if diffs else None
    consistency = "ok"
    if avg_diff is not None and avg_diff > max_avg_abs_iv_diff:
        consistency = "degraded"
    if not diffs:
        consistency = "no_overlap"

    if not diffs:
        description = (
            f"{primary_name} 與 {secondary_name} 沒有可比對的重疊合約，"
            f"無法交叉驗證，請確認兩邊抓的是同一標的。"
        )
    else:
        description = (
            f"{primary_name} 與 {secondary_name} 共有 {len(common_keys)} 張重疊合約，"
            f"IV 平均絕對差 {avg_diff:.2%}"
        )
        if consistency == "ok":
            description += f"（門檻 {max_avg_abs_iv_diff:.0%} 內），兩源整體一致，資料可信"
        else:
            description += f"，超過門檻 {max_avg_abs_iv_diff:.0%}，兩源整體背離，分析結果應降低信心"
        if outliers:
            description += (
                f"；其中 {len(outliers)} 張合約背離超過單約門檻 {max_abs_iv_diff:.0%}，"
                f"涉及這些合約的訊號建議人工複核"
            )
        description += "。"

    return {
        "primary_source": primary_name,
        "secondary_source": secondary_name,
        "matched_contracts": len(common_keys),
        "primary_only": len(primary_by_key) - len(common_keys),
        "secondary_only": len(secondary_by_key) - len(common_keys),
        "avg_abs_iv_diff": round(avg_diff, 6) if avg_diff is not None else None,
        "median_abs_iv_diff": round(median(diffs), 6) if diffs else None,
        "max_observed_abs_iv_diff": round(max(diffs), 6) if diffs else None,
        "outlier_threshold": max_abs_iv_diff,
        "outliers": outliers,
        "consistency": consistency,
        "description": description,
    }
