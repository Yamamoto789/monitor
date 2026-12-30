"""
timeseries.py
-------------
快照時間序列層（watchlist-scan 設計文檔裡的 B 項）：比對同一標的隨時間的快照，
抓「新出現的異動」「連續 N 次擴大」「OI 淨增減」——尾部風險預警的靈魂不在
橫斷面的絕對值，而在時間軸上的變化。

快照來源與格式完全沿用 scan.py：snapshots/<時間戳>/<SYMBOL>.json（完整分析結果）。
`--live ... --snapshot` 與 `--scan` 都會產生這種快照，兩者互通。

提供的比對能力：
1. 訊號 diff：latest vs 前一次快照，哪些訊號是新出現的、哪些已消失
   （以 到期日+類型+side+履約價區間重疊 判定同一訊號，容忍 zone 邊界漂移）
2. OI 變化：逐 (到期日, 履約價, call/put) 的未平倉量增減 top N——
   判別「保險堆積 vs 移倉」的直接證據（移倉會在另一個到期日出現對應減倉）
3. 趨勢與連續性：近月 ATM IV / 遠月 put skew / 遠虛值 Put 總 OI 三條序列的
   連續上升/下降次數（「連續三天擴大」的數據基礎）
4. Vol of Vol：近月 ATM IV 逐次變化的標準差（隱含波動率本身的波動）——
   需要至少 min_vol_of_vol_points 個快照，不足時誠實回 null 而不是編數字
5. OPEX／期限遷移：比較相鄰快照的最近到期與次期限 Absolute/Net GEX，只有
   「近月縮減 + 次期限增加」同時成立時才標記候選承接；Gamma 重定價仍列為限制

除 load_series/save_snapshot 外皆為純函數。
"""

from typing import Any
from collections.abc import Callable
import json
import re
from datetime import datetime
from pathlib import Path
from snapshot_io import write_snapshot
from statistics import mean, median, stdev

from moneyness import classify_moneyness_zone

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"

_SAFE_SYMBOL = re.compile(r"^[A-Za-z0-9._-]+$")


def load_timeseries_params() -> dict:
    with open(CONFIG_DIR / "timeseries_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# 快照 I/O（與 scan.py 的目錄格式互通）
# ---------------------------------------------------------------------------

def save_snapshot(result: dict, snapshot_dir: Path, now_fn: Callable[[], datetime] = datetime.now) -> Path:
    """把單一標的的完整分析結果寫成快照，回傳寫入路徑"""
    symbol = result["symbol"]
    if not _SAFE_SYMBOL.match(symbol):
        raise ValueError(f"symbol 含有不允許的字元: {symbol}")

    timestamp = now_fn().strftime("%Y%m%d_%H%M%S")
    run_dir = snapshot_dir / timestamp
    suffix = 1
    while (run_dir / f"{symbol}.json").exists():
        run_dir = snapshot_dir / f"{timestamp}_{suffix}"
        suffix += 1
    path = run_dir / f"{symbol}.json"
    write_snapshot(path, result, indent=2)
    return path


def load_series(symbol: str, snapshot_dir: Path, max_snapshots: int = 30) -> list:
    """讀取該標的的全部快照，依目錄時間戳排序（舊到新），最多取最近 max_snapshots 份"""
    if not snapshot_dir.exists():
        return []
    entries = []
    for run_dir in sorted(snapshot_dir.iterdir()):
        f = run_dir / f"{symbol}.json"
        if f.exists():
            with open(f, "r", encoding="utf-8") as fh:
                entries.append({"run": run_dir.name, "result": json.load(fh)})
    return entries[-max_snapshots:]


def load_realized_closes(symbol: str, snapshot_dir: Path, max_sessions: int = 30) -> list[float]:
    """Extract one closing proxy per session from saved post-close snapshots."""
    entries = load_series(symbol, snapshot_dir, max_snapshots=max_sessions * 3)
    by_session = {}
    for entry in entries:
        result = entry.get("result", {})
        value = result.get("underlying_price")
        timestamp = result.get("timestamp")
        if isinstance(value, (int, float)) and value > 0 and isinstance(timestamp, str):
            by_session[timestamp[:10]] = float(value)
    return [by_session[key] for key in sorted(by_session)][-max_sessions:]


# ---------------------------------------------------------------------------
# 純函數：diff 與趨勢
# ---------------------------------------------------------------------------

def _parse_zone(zone: str) -> tuple[float, float] | None:
    parts = str(zone).split("-")
    try:
        lo = float(parts[0])
        hi = float(parts[-1])
        return min(lo, hi), max(lo, hi)
    except ValueError:
        return None


def _same_signal(a: dict, b: dict) -> bool:
    """同一訊號的判定：到期日+類型+side 相同，且履約價區間重疊（容忍 zone 邊界漂移）"""
    if (a["expiration"], a["type"], a.get("side")) != (b["expiration"], b["type"], b.get("side")):
        return False
    za, zb = _parse_zone(a["strike_zone"]), _parse_zone(b["strike_zone"])
    if za is None or zb is None:
        return a["strike_zone"] == b["strike_zone"]
    return za[0] <= zb[1] and zb[0] <= za[1]


def diff_signals(prev_signals: list, latest_signals: list) -> dict:
    """回傳 {new: 新出現的訊號, resolved: 已消失的訊號}"""
    new = [s for s in latest_signals if not any(_same_signal(s, p) for p in prev_signals)]
    resolved = [p for p in prev_signals if not any(_same_signal(p, s) for s in latest_signals)]
    return {"new": new, "resolved": resolved}


def _oi_map(result: dict) -> dict:
    """從 matrix 抽出 {(expiration, strike, side): oi}"""
    out = {}
    values = result.get("matrix", {}).get("values", {}).get("open_interest", {})
    for exp, row in values.items():
        for strike_str, cell in row.items():
            if not isinstance(cell, dict):
                continue
            for side in ("call", "put"):
                oi = cell.get(side)
                if oi is not None:
                    out[(exp, float(strike_str), side)] = oi
    return out


def _source_metadata(result: dict) -> dict:
    provenance = result.get("provenance") or {}
    context = result.get("context") or {}
    return (
        provenance.get("source_metadata")
        or context.get("source_metadata")
        or {}
    )


def _contract_status_key(key: tuple) -> str:
    expiration, strike, side = key
    return f"{expiration}|{float(strike):g}|{side}"


def _missing_contract_status(result: dict, key: tuple) -> str:
    """Explain an absent contract without inventing an OI value."""
    explicit = (_source_metadata(result).get("contract_observation_status") or {}).get(
        _contract_status_key(key)
    )
    if explicit in {"filtered", "not_listed", "missing_from_snapshot", "expired"}:
        return explicit

    expiration = key[0]
    timestamp = result.get("timestamp")
    market = result.get("market")
    if timestamp and market:
        try:
            from market_calendar import year_fraction_to_expiry
            if year_fraction_to_expiry(timestamp, expiration, market) <= 0:
                return "expired"
        except (KeyError, TypeError, ValueError):
            pass
    return "missing_from_snapshot"


def diff_oi(prev_result: dict, latest_result: dict, top_n: int = 10,
            deep_otm_moneyness: float = 0.20) -> list:
    """Compare OI only when both snapshots observed the contract.

    An absent row is not zero.  Missing, filtered, delisted and expired rows
    stay explicit and never become a fabricated positive/negative OI change.
    """
    prev_oi, latest_oi = _oi_map(prev_result), _oi_map(latest_result)
    spot = latest_result.get("underlying_price") or 0
    changes = []
    for key in set(prev_oi) | set(latest_oi):
        previous_observed = key in prev_oi
        latest_observed = key in latest_oi
        before = prev_oi.get(key)
        after = latest_oi.get(key)
        if before is not None and after is not None:
            observation_status = "observed_zero" if after == 0 else "observed"
            change = after - before
        elif latest_observed:
            observation_status = "newly_observed"
            change = None
        else:
            observation_status = _missing_contract_status(latest_result, key)
            change = None
        if change == 0 and previous_observed and latest_observed:
            continue
        exp, strike, side = key
        zone = ""
        if spot:
            zone = classify_moneyness_zone(
                side, strike, spot, deep_otm_threshold=deep_otm_moneyness
            )
        changes.append({
            "expiration": exp, "strike": strike, "type": side, "zone": zone,
            "oi_before": round(before, 2) if before is not None else None,
            "oi_after": round(after, 2) if after is not None else None,
            "change": round(change, 2) if change is not None else None,
            "observation_status": observation_status,
        })
    changes.sort(key=lambda c: (
        c["change"] is None,
        -abs(c["change"]) if c["change"] is not None else 0.0,
        c["expiration"], c["strike"], c["type"],
    ))
    return changes[:top_n]


def _series_values(entries: list, extractor: Callable) -> list:
    """對每份快照套用抽取函數，回傳 [(run, value)]，抽不到的略過"""
    out = []
    for e in entries:
        try:
            v = extractor(e["result"])
        except (KeyError, IndexError, TypeError):
            v = None
        if v is not None:
            out.append({"run": e["run"], "value": round(float(v), 6)})
    return out


def _front_atm_iv(result: dict) -> float | None:
    return result["metrics"]["implied_volatility_term_structure"][0]["atm_iv"]


def _far_put_skew(result: dict) -> float | None:
    return result["metrics"]["skew_by_expiration"][-1]["put_skew"]


def _deep_otm_put_oi(result: dict, threshold: float = 0.20) -> float | None:
    spot = result.get("underlying_price") or 0
    if not spot:
        return None
    total = 0.0
    for (exp, strike, side), oi in _oi_map(result).items():
        if side == "put" and strike / spot <= (1 - threshold):
            total += oi
    return total


def _median_relative_spread(result: dict) -> float | None:
    values = result.get("matrix", {}).get("values", {}).get("relative_spread_width", {})
    spreads: list[float] = []
    for row in values.values():
        for cell in row.values():
            if not isinstance(cell, dict):
                continue
            spreads.extend(
                float(value) for value in cell.values()
                if isinstance(value, (int, float)) and value >= 0
            )
    return median(spreads) if spreads else None


def spread_deterioration(values: list[float], min_history_points: int = 5,
                         z_threshold: float = 2.5) -> dict:
    """Robust latest-vs-history spread Z score; current width alone is not deterioration."""
    if len(values) < min_history_points + 1:
        return {
            "status": "insufficient_history",
            "history_points": max(0, len(values) - 1),
            "current_median_relative_spread": values[-1] if values else None,
            "robust_z_score": None,
            "deteriorating": None,
        }
    history, current = values[:-1], values[-1]
    baseline = median(history)
    mad = median([abs(value - baseline) for value in history])
    robust_z: float | None
    if mad > 0:
        robust_z = 0.67448975 * (current - baseline) / mad
        status = "available"
    else:
        sample_stdev = stdev(history) if len(history) >= 2 else 0.0
        robust_z = (current - mean(history)) / sample_stdev if sample_stdev > 0 else None
        status = "flat_baseline" if robust_z is None else "available"
    return {
        "status": status,
        "history_points": len(history),
        "current_median_relative_spread": round(current, 6),
        "baseline_median_relative_spread": round(baseline, 6),
        "absolute_change": round(current - baseline, 6),
        "robust_z_score": round(robust_z, 6) if robust_z is not None else None,
        "z_threshold": z_threshold,
        "deteriorating": (
            robust_z >= z_threshold
            if robust_z is not None else current > baseline
        ),
    }


def tail_streak(values: list) -> dict:
    """序列尾端的連續同向變化：{direction: up/down/flat, length}"""
    if len(values) < 2:
        return {"direction": "flat", "length": 0}
    diffs = [b - a for a, b in zip(values, values[1:])]
    last = diffs[-1]
    if last == 0:
        return {"direction": "flat", "length": 0}
    direction = "up" if last > 0 else "down"
    length = 0
    for d in reversed(diffs):
        if (d > 0) == (last > 0) and d != 0:
            length += 1
        else:
            break
    return {"direction": direction, "length": length}


def vol_of_vol(values: list, min_points: int) -> float | None:
    """近月 ATM IV 逐次變化的標準差；快照數不足時回 None（不編數字）"""
    if len(values) < min_points:
        return None
    diffs = [b - a for a, b in zip(values, values[1:])]
    if len(diffs) < 2:
        return None
    return round(stdev(diffs), 6)


def _expiration_rows(result: dict) -> list:
    rows = result.get("exposure", {}).get("per_expiration", [])
    return sorted(
        [row for row in rows if isinstance(row, dict) and row.get("expiration")],
        key=lambda row: str(row["expiration"]),
    )


def _gex_regime(value: Any, dealer_model: str) -> str:
    if dealer_model == "unsigned_absolute_gamma":
        return "unavailable"
    if not isinstance(value, (int, float)):
        return "unavailable"
    if value > 0:
        return "long"
    if value < 0:
        return "short"
    return "neutral"


def analyze_opex_migration(prev_result: dict, latest_result: dict,
                           min_change_ratio: float = 0.02) -> dict:
    """Compare adjacent snapshots for evidence of front-to-next-expiry migration.

    GEX changes combine OI, IV, time decay and spot movement.  The output therefore
    says *candidate replacement*, never observed rollover, even when the two legs
    move in the expected directions.
    """
    prev_rows, latest_rows = _expiration_rows(prev_result), _expiration_rows(latest_result)
    if not prev_rows or not latest_rows:
        return {
            "status": "unavailable",
            "reason": "相鄰快照缺少按到期日拆分的 GEX。",
        }

    prev_exposure, latest_exposure = prev_result.get("exposure", {}), latest_result.get("exposure", {})
    prev_model = prev_exposure.get("dealer_position_model")
    latest_model = latest_exposure.get("dealer_position_model")
    if prev_model != latest_model:
        return {
            "status": "incompatible",
            "reason": "相鄰快照使用不同 Dealer position model，不能比較期限 GEX。",
            "previous_model": prev_model,
            "latest_model": latest_model,
        }

    previous_by_exp = {row["expiration"]: row for row in prev_rows}
    latest_by_exp = {row["expiration"]: row for row in latest_rows}
    front = prev_rows[0]
    front_expiration = front["expiration"]
    next_row = prev_rows[1] if len(prev_rows) > 1 else next(
        (row for row in latest_rows if row["expiration"] != front_expiration), None)
    next_expiration = next_row.get("expiration") if next_row else None

    latest_date = str(latest_result.get("timestamp") or "")[:10]
    front_after_row = latest_by_exp.get(front_expiration)
    front_expired = front_after_row is None and bool(latest_date and latest_date > front_expiration)
    if front_after_row is None and not front_expired:
        return {
            "status": "unavailable",
            "reason": "最近到期在新快照中缺席，但尚不能確認已到期；不把缺資料當成 Gamma 歸零。",
            "front_expiration": front_expiration,
        }

    def amount(row: dict | None, key: str, default: float = 0.0) -> float:
        value = row.get(key) if row else default
        return float(value) if isinstance(value, (int, float)) else float(default)

    front_before_abs = amount(front, "absolute_gex_usd_per_pct")
    front_after_abs = amount(front_after_row, "absolute_gex_usd_per_pct")
    front_before_net = amount(front, "net_gex_usd_per_pct")
    front_after_net = amount(front_after_row, "net_gex_usd_per_pct")

    next_before_row = previous_by_exp.get(next_expiration) if next_expiration else None
    next_after_row = latest_by_exp.get(next_expiration) if next_expiration else None
    if next_expiration and next_after_row is None and (not latest_date or latest_date <= next_expiration):
        return {
            "status": "unavailable",
            "reason": "次期限在新快照中缺席且尚未到期；不把缺資料當成 Gamma 歸零。",
            "front_expiration": front_expiration,
            "next_expiration": next_expiration,
        }
    next_before_abs = amount(next_before_row, "absolute_gex_usd_per_pct")
    next_after_abs = amount(next_after_row, "absolute_gex_usd_per_pct")
    next_before_net = amount(next_before_row, "net_gex_usd_per_pct")
    next_after_net = amount(next_after_row, "net_gex_usd_per_pct")

    front_change = front_after_abs - front_before_abs
    next_change = next_after_abs - next_before_abs
    front_reduction = max(-front_change, 0.0)
    next_increase = max(next_change, 0.0)
    materiality_floor = max(front_before_abs * max(min_change_ratio, 0.0), 1.0)
    front_reduction_material = front_reduction >= materiality_floor
    next_increase_material = next_increase >= materiality_floor
    candidate = front_reduction_material and next_increase_material
    replacement_ratio = next_increase / front_reduction if candidate and front_reduction else None

    if replacement_ratio is not None and replacement_ratio < 0.5:
        state = "partial_replacement"
        interpretation = "近月模型 Gamma 明顯縮減，次期限同步增加但承接不足一半；整體敏感度可能下降。"
    elif replacement_ratio is not None and replacement_ratio <= 1.5:
        state = "candidate_roll"
        interpretation = "近月縮減與次期限增加同步出現，形成候選期限遷移；仍需以 ΔOI 驗證是否真實移倉。"
    elif candidate:
        state = "expansion_beyond_roll"
        interpretation = "次期限增加量明顯高於近月縮減量，較像承接之外還有新增 Gamma，而非單純等量移倉。"
    elif front_reduction_material:
        state = "unreplaced_rolloff"
        interpretation = "近月模型 Gamma 明顯縮減，但次期限沒有同步增加；目前較像未被承接的到期釋放。"
    elif front_change >= materiality_floor:
        state = "front_expiry_building"
        interpretation = "最近到期模型 Gamma 仍在增加，尚未出現 roll-off；臨近到期的 Gamma 重定價可能主導變化。"
    else:
        state = "no_material_shift"
        interpretation = "相鄰快照沒有形成足夠大的近月縮減與次期限增加，暫無明確期限遷移證據。"

    previous_total = prev_exposure.get("total_gex_usd_per_pct")
    latest_total = latest_exposure.get("total_gex_usd_per_pct")
    previous_regime = _gex_regime(previous_total, prev_model)
    latest_regime = _gex_regime(latest_total, latest_model)
    previous_flip = prev_exposure.get("gamma_flip_level")
    latest_flip = latest_exposure.get("gamma_flip_level")
    flip_change = (
        round(float(latest_flip) - float(previous_flip), 6)
        if isinstance(previous_flip, (int, float)) and isinstance(latest_flip, (int, float)) else None
    )
    latest_significance = latest_exposure.get("market_significance") or {}
    latest_adv = latest_significance.get("average_daily_dollar_volume_20d")
    latest_depth = latest_significance.get("order_book_depth_usd_1pct")
    latest_adv = float(latest_adv) if isinstance(latest_adv, (int, float)) and latest_adv > 0 else None
    latest_depth = float(latest_depth) if isinstance(latest_depth, (int, float)) and latest_depth > 0 else None

    return {
        "status": "available",
        "classification": state,
        "candidate_expiry_migration": candidate,
        "previous_timestamp": prev_result.get("timestamp"),
        "latest_timestamp": latest_result.get("timestamp"),
        "front_expiration": front_expiration,
        "front_expired_between_snapshots": front_expired,
        "next_expiration": next_expiration,
        "front_absolute_gex_before": round(front_before_abs, 0),
        "front_absolute_gex_after": round(front_after_abs, 0),
        "front_absolute_gex_change": round(front_change, 0),
        "front_net_gex_change": round(front_after_net - front_before_net, 0),
        "next_absolute_gex_before": round(next_before_abs, 0) if next_expiration else None,
        "next_absolute_gex_after": round(next_after_abs, 0) if next_expiration else None,
        "next_absolute_gex_change": round(next_change, 0) if next_expiration else None,
        "next_net_gex_change": round(next_after_net - next_before_net, 0) if next_expiration else None,
        "candidate_replacement_ratio": round(replacement_ratio, 6) if replacement_ratio is not None else None,
        "front_reduction_to_adv_20d_ratio": (
            round(front_reduction / latest_adv, 6) if latest_adv else None
        ),
        "next_increase_to_adv_20d_ratio": (
            round(next_increase / latest_adv, 6) if latest_adv else None
        ),
        "front_reduction_to_order_book_depth_1pct_ratio": (
            round(front_reduction / latest_depth, 6) if latest_depth else None
        ),
        "liquidity_hedge_instrument": latest_significance.get("hedge_instrument"),
        "materiality_floor_usd_per_pct": round(materiality_floor, 0),
        "previous_total_gex_usd_per_pct": previous_total,
        "latest_total_gex_usd_per_pct": latest_total,
        "previous_regime": previous_regime,
        "latest_regime": latest_regime,
        "regime_changed": previous_regime != latest_regime,
        "gamma_flip_change": flip_change,
        "interpretation": interpretation,
        "confirmation": "候選承接需再確認相同到期日的 ΔOI、成交方向與開平倉；只看 GEX 變化不能證明資金真的移倉。",
        "limitations": [
            "Absolute GEX 會因現價、IV、剩餘時間和 Gamma 重定價改變，不只受 OI 影響。",
            "公開 OI 通常不是盤中即時值，兩份同日快照可能主要反映 Greeks 重估而不是持倉遷移。",
        ],
    }


def analyze_series(symbol: str, snapshot_dir: Path, params: dict | None = None) -> dict:
    """主入口：讀該標的的快照序列，輸出時間序列比對報告（含中文解釋層）"""
    if params is None:
        params = load_timeseries_params()

    entries = load_series(symbol, snapshot_dir, params.get("max_snapshots", 30))
    if len(entries) < 2:
        return {
            "symbol": symbol,
            "snapshots_used": len(entries),
            "opex_migration": {
                "status": "insufficient_history",
                "reason": "OPEX／期限遷移至少需要 2 份使用相同 Dealer model 的快照。",
            },
            "opex_migration_history": [],
            "description": (
                f"目前只有 {len(entries)} 份快照，時間序列比對至少需要 2 份。"
                f"用 --live {symbol} --snapshot（或 --scan）定期累積後再跑 --diff。"
            ),
        }

    latest, prev = entries[-1], entries[-2]
    sig_diff = diff_signals(prev["result"].get("signals", []), latest["result"].get("signals", []))
    oi_changes = diff_oi(prev["result"], latest["result"],
                         params.get("top_oi_changes", 10), params.get("deep_otm_moneyness", 0.20))

    deep = params.get("deep_otm_moneyness", 0.20)
    trends = {
        "front_atm_iv": _series_values(entries, _front_atm_iv),
        "far_put_skew": _series_values(entries, _far_put_skew),
        "deep_otm_put_oi": _series_values(entries, lambda r: _deep_otm_put_oi(r, deep)),
        "median_relative_spread": _series_values(entries, _median_relative_spread),
    }
    streaks = {name: tail_streak([p["value"] for p in series]) for name, series in trends.items()}
    vov = vol_of_vol([p["value"] for p in trends["front_atm_iv"]],
                     params.get("min_vol_of_vol_points", 5))
    liquidity = spread_deterioration(
        [p["value"] for p in trends["median_relative_spread"]],
        params.get("min_spread_history_points", 5),
        params.get("spread_z_threshold", 2.5),
    )
    migration_history = [
        analyze_opex_migration(
            before["result"], after["result"],
            params.get("opex_migration_min_change_ratio", 0.02),
        )
        for before, after in zip(entries, entries[1:])
    ]
    opex_migration = migration_history[-1]

    # --- 中文解釋層 ---
    parts = [f"共比對 {len(entries)} 份快照（{entries[0]['run']} ~ {latest['run']}）"]
    if sig_diff["new"]:
        heads = "、".join(f"{s['expiration']} {s['strike_zone']} {s['type']}" for s in sig_diff["new"][:3])
        parts.append(f"新出現 {len(sig_diff['new'])} 個訊號（{heads}）——這是上一份快照沒有的異動")
    else:
        parts.append("沒有新出現的訊號")
    if sig_diff["resolved"]:
        parts.append(f"{len(sig_diff['resolved'])} 個舊訊號已消失")

    _TREND_LABEL = {
        "front_atm_iv": "近月 ATM IV",
        "far_put_skew": "遠月 put skew",
        "deep_otm_put_oi": "遠虛值 Put 總持倉",
        "median_relative_spread": "期權鏈中位相對價差",
    }
    for name, st in streaks.items():
        if st["length"] >= params.get("streak_alert", 3):
            word = "連續上升" if st["direction"] == "up" else "連續下降"
            parts.append(f"{_TREND_LABEL[name]}已{word} {st['length']} 次——趨勢性變化，非單日雜訊")

    comparable_oi_changes = [row for row in oi_changes if row["change"] is not None]
    if comparable_oi_changes:
        top = comparable_oi_changes[0]
        parts.append(
            f"OI 變化最大：{top['expiration']} {top['strike']:,.0f} {top['type']} "
            f"{'增' if top['change'] > 0 else '減'} {abs(top['change']):,.1f} 張"
            f"{'（遠虛值）' if top['zone'] == 'DEEP_OTM' else ''}"
        )
    incomplete_oi = [row for row in oi_changes if row["change"] is None]
    if incomplete_oi:
        parts.append(
            f"{len(incomplete_oi)} 個合約只在單一快照出現或已到期／被過濾，"
            "未把缺失資料當成 OI 歸零"
        )
    if liquidity["status"] == "available" and liquidity["deteriorating"]:
        parts.append(
            "流動性惡化：當前中位相對價差高於歷史基線 "
            f"{liquidity['robust_z_score']:.2f} 個 robust Z"
        )
    if vov is not None:
        parts.append(f"Vol of Vol（近月 ATM IV 逐次變化的標準差）= {vov:.4f}")
    else:
        parts.append(f"Vol of Vol 需至少 {params.get('min_vol_of_vol_points', 5)} 份快照，目前不足，不輸出估值")
    if opex_migration.get("status") == "available":
        parts.append(f"OPEX／期限遷移：{opex_migration['interpretation']}")
    else:
        parts.append(f"OPEX／期限遷移不可比較：{opex_migration.get('reason', '資料不足')}")

    return {
        "symbol": symbol,
        "snapshots_used": len(entries),
        "window": {"from": entries[0]["run"], "to": latest["run"]},
        "new_signals": sig_diff["new"],
        "resolved_signals": sig_diff["resolved"],
        "oi_top_changes": oi_changes,
        "trends": trends,
        "streaks": streaks,
        "vol_of_vol": vov,
        "liquidity_deterioration": liquidity,
        "opex_migration": opex_migration,
        "opex_migration_history": migration_history,
        "description": "；".join(parts) + "。",
    }


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    symbol = sys.argv[1] if len(sys.argv) > 1 else "BTC"
    snapshot_dir = Path(__file__).resolve().parent.parent / "snapshots"
    print(json.dumps(analyze_series(symbol, snapshot_dir), indent=2, ensure_ascii=False))
