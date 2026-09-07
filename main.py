"""
main.py
-------
CLI 統一入口：串接 normalize -> metrics -> matrix -> signals，輸出 PRD 規格的完整標準 JSON

用法：
    python main.py examples/scene_normal.json
    （不帶參數時預設跑 examples/scene_normal.json）

職責：
- 呼叫各模組算好各自的區塊 (metrics / matrix / signals)，自己不重新計算任何指標
- 額外綜合出 summary 區塊（market_expectation / tail_risk / skew_direction /
  volatility_regime + 中文 description），這是唯一在 main.py 現場組裝的邏輯，
  依據讀自 config/summary_params.json 的門檻判斷，不寫死在程式裡
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

ROOT_DIR = Path(__file__).resolve().parent
SRC_DIR = ROOT_DIR / "src"
CONFIG_DIR = ROOT_DIR / "config"

sys.path.insert(0, str(SRC_DIR))

from normalize import normalize_options_chain  # noqa: E402
from metrics import compute_all_metrics  # noqa: E402
from matrix import build_matrix  # noqa: E402
from signals import compute_abnormal_activity_scores, generate_signals, load_scoring_weights  # noqa: E402
from scan import resolve_ticker_list, run_scan, format_scan_table  # noqa: E402
from exposure import compute_exposure, load_exposure_params  # noqa: E402
from timeseries import save_snapshot, analyze_series, load_realized_closes  # noqa: E402
from levels import build_levels, build_oi_profile  # noqa: E402
from intraday import build_intraday_outlook  # noqa: E402
from data_quality import assess_data_quality  # noqa: E402
from source_compatibility import recommended_source, validate_source_symbol  # noqa: E402
from market_hours import default_options_source  # noqa: E402
from strategy_planner import plan_strategy  # noqa: E402
from dte import record_in_scope, scope_normalized_chain, summarize_dte_buckets  # noqa: E402


def load_summary_params() -> dict:
    with open(CONFIG_DIR / "summary_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


def load_intraday_params() -> dict:
    with open(CONFIG_DIR / "intraday_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# summary 綜合邏輯
# ---------------------------------------------------------------------------

def _market_expectation(put_call_volume_ratio, thresholds: dict) -> str:
    if put_call_volume_ratio is None:
        return "unknown"
    ratio = put_call_volume_ratio
    if ratio >= thresholds["bearish"]:
        return "bearish"
    if ratio >= thresholds["neutral_to_bearish"]:
        return "neutral_to_bearish"
    if ratio <= thresholds["bullish"]:
        return "bullish"
    if ratio <= thresholds["neutral_to_bullish"]:
        return "neutral_to_bullish"
    return "neutral"


def _overall_tail_risk(tail_activity_by_expiration: list) -> str:
    levels = []
    for row in tail_activity_by_expiration:
        levels.append(row["left_tail_risk"])
        levels.append(row["right_tail_risk"])
    if not levels:
        return "unknown"
    if "high" in levels:
        return "high"
    if "elevated" in levels:
        return "elevated"
    if any(
        row.get("left_tail_risk") == "low" and row.get("right_tail_risk") == "low"
        for row in tail_activity_by_expiration
    ):
        return "normal"
    return "unknown"


def _dominant_skew_direction(skew_by_expiration: list) -> str:
    """取近月(第一筆，因 skew_by_expiration 已依到期日排序)的 skew_direction 代表整體"""
    if not skew_by_expiration:
        return "unknown"
    return skew_by_expiration[0]["skew_direction"]


def _volatility_regime(term_structure: list, market_params_used: dict, thresholds: dict):
    # ATM IV is a tenor-specific quantity.  Do not average IVs from unrelated
    # expiries into a synthetic level; use the nearest available ATM node as
    # the representative current risk level.
    ivs = [t["atm_iv"] for t in term_structure if t.get("atm_iv") is not None]
    if not ivs:
        return "unknown", None

    overall_avg_iv = ivs[0]
    typical_range = market_params_used.get("typical_iv_range")
    if not typical_range or typical_range[1] <= typical_range[0]:
        return "unknown", overall_avg_iv

    low, high = typical_range
    pct = (overall_avg_iv - low) / (high - low)
    if pct <= thresholds["low_pct"]:
        regime = "low"
    elif pct >= thresholds["high_pct"]:
        regime = "high"
    else:
        regime = "normal"
    return regime, overall_avg_iv


_EXPECTATION_LABEL = {
    "bearish": "偏空", "neutral_to_bearish": "中性偏空",
    "neutral_to_bullish": "中性偏多", "bullish": "偏多", "neutral": "中性",
    "unknown": "資料不足",
}
_SKEW_LABEL = {
    "put_skew": "Put 溢價較高（左尾避險需求較強）",
    "call_skew": "Call 溢價較高（右尾投機需求較強）",
    "neutral": "Put/Call 溢價相近，無明顯偏斜",
    "unknown": "資料不足無法判斷偏斜方向",
}
_REGIME_LABEL = {"low": "偏低", "normal": "正常", "high": "偏高"}


def _build_summary_description(
    symbol: str, market_expectation: str, tail_risk: str, skew_direction: str,
    volatility_regime: str, overall_avg_iv, signals: list,
) -> str:
    parts = []

    if market_expectation == "unknown":
        parts.append(f"{symbol} 期權市場缺少可用的 Put/Call 成交量比，無法判斷整體部位方向")
    else:
        expectation_label = _EXPECTATION_LABEL.get(market_expectation, market_expectation)
        parts.append(f"{symbol} 期權市場的 Put/Call 成交量比顯示整體部位偏向「{expectation_label}」")

    skew_label = _SKEW_LABEL.get(skew_direction, skew_direction)
    parts.append(f"近月價外合約呈現{skew_label}")

    if tail_risk == "unknown":
        parts.append("缺少可用的到期日尾部資料，無法判斷尾部風險")
    elif tail_risk == "normal":
        parts.append("各到期日的遠虛值合約皆未出現 IV、Volume 或 OI 的異常堆積，尾部風險正常")
    else:
        tail_signals = [s for s in signals if s["type"] == "tail_risk_change"]
        if tail_signals:
            sides = sorted({"左尾" if "Put" in s["description"] else "右尾" for s in tail_signals})
            severity_word = "明顯" if tail_risk == "high" else "略為"
            parts.append(
                f"偵測到{'、'.join(sides)}活動{severity_word}升高；"
                "是否為避險或方向押注仍需逐筆成交方向驗證"
            )
        else:
            parts.append(
                f"尾部活動分數評估為「{tail_risk}」；"
                "快照只能確認定價、成交量或 OI 集中，仍需逐筆成交方向驗證"
            )

    if volatility_regime != "unknown" and overall_avg_iv is not None:
        regime_label = _REGIME_LABEL.get(volatility_regime, volatility_regime)
        parts.append(f"整體 IV 水位落在該市場歷史常態的{regime_label}區間（平均 IV 約 {overall_avg_iv:.1%}）")

    return "；".join(parts) + "。"


def build_summary(normalized: dict, metrics: dict, signals: list, summary_params: dict) -> dict:
    term_structure = metrics["implied_volatility_term_structure"]
    tail_activity = metrics.get(
        "tail_activity_by_expiration",
        metrics.get("kurtosis_by_expiration", []),
    )
    skew = metrics["skew_by_expiration"]

    market_expectation = _market_expectation(
        metrics["put_call_volume_ratio"], summary_params["market_expectation_thresholds"]
    )
    tail_risk = _overall_tail_risk(tail_activity)
    skew_direction = _dominant_skew_direction(skew)
    volatility_regime, overall_avg_iv = _volatility_regime(
        term_structure, normalized["market_params_used"], summary_params["volatility_regime_thresholds"]
    )

    description = _build_summary_description(
        normalized["symbol"], market_expectation, tail_risk, skew_direction,
        volatility_regime, overall_avg_iv, signals,
    )

    return {
        "market_expectation": market_expectation,
        "tail_risk": tail_risk,
        "skew_direction": skew_direction,
        "volatility_regime": volatility_regime,
        "description": description,
    }


# ---------------------------------------------------------------------------
# 整合入口
# ---------------------------------------------------------------------------

def run_from_raw(
    raw: dict,
    *,
    source: str | None = None,
    evaluated_at: str | datetime | None = None,
    dealer_position_model: str | None = None,
    playbook_request: dict | None = None,
    dte_scope: dict | str | None = None,
    pit_episode_store_path: str | Path | None = None,
) -> dict:
    full_normalized = normalize_options_chain(raw)
    full_active_normalized, _ = scope_normalized_chain(full_normalized, "all")
    normalized, resolved_dte_scope = scope_normalized_chain(full_normalized, dte_scope)
    options = normalized["options"]
    scoped_raw = dict(raw)
    if pit_episode_store_path is not None:
        scoped_raw["pit_episode_store_path"] = str(pit_episode_store_path)
    if resolved_dte_scope["mode"] != "all":
        for field in ("trades", "enriched_trades", "open_close"):
            if field in raw:
                scoped_raw[field] = [row for row in (raw.get(field) or [])
                                     if isinstance(row, dict) and record_in_scope(
                                         row, resolved_dte_scope, as_of=full_normalized["timestamp"],
                                         market=full_normalized.get("market", "US_EQUITY"))]
        # Historical OI/skew/research rows are keyed by prior snapshots, so a
        # current DTE selection cannot be replayed against them safely. Keep
        # PIT current contracts intact but suppress scope-mismatched history.
        for field in ("oi_history", "historical_options", "historical_directional",
                      "research_history", "research_peers"):
            if field in raw:
                scoped_raw[field] = []

    metrics = compute_all_metrics(normalized)

    scoring_config = load_scoring_weights()
    norm_cfg = scoring_config["normalization_method"]
    scored_contracts = compute_abnormal_activity_scores(
        options,
        scoring_config["abnormal_activity_weights"],
        norm_cfg["z_score_cap"],
        norm_cfg["min_confidence_peers"],
    )
    signals = generate_signals(options, scored_contracts, scoring_config)

    matrix = build_matrix(
        normalized, metrics["tail_activity_by_expiration"], scored_contracts
    )

    summary_params = load_summary_params()
    summary = build_summary(normalized, metrics, signals, summary_params)

    exposure_params = load_exposure_params()
    if dealer_position_model:
        exposure_params["dealer_position_model"] = dealer_position_model
    exposure = compute_exposure(normalized, exposure_params)
    full_exposure = exposure if resolved_dte_scope["mode"] == "all" else compute_exposure(full_active_normalized, exposure_params)
    bucket_normalized, bucket_exposure = full_active_normalized, full_exposure
    if raw.get("pit_mode") == "STRICT_RESEARCH_PIT":
        from options_snapshot import build_options_analytics_snapshot
        bucket_snapshot = build_options_analytics_snapshot(
            full_active_normalized, raw, pit_mode="STRICT_RESEARCH_PIT")
        bucket_normalized = {**full_active_normalized, "options": bucket_snapshot["contracts"]}
        bucket_exposure = compute_exposure(bucket_normalized, exposure_params)
    dte_bucket_summary = summarize_dte_buckets(bucket_normalized, bucket_exposure)
    from options_intelligence import build_options_intelligence
    options_source = source or normalized.get("context", {}).get("source") or raw.get("source")
    options_intelligence = build_options_intelligence(
        normalized, {**scoped_raw, "source": options_source}, exposure)
    levels = build_levels(normalized, exposure)
    full_levels = build_levels(full_active_normalized, full_exposure)

    source_name = source or normalized.get("context", {}).get("source") or "snapshot"
    intraday_params = load_intraday_params()
    quality = assess_data_quality(
        normalized, source_name, intraday_params["data_quality"], evaluated_at=evaluated_at)
    source_metadata = normalized.get("context", {}).get("source_metadata") or {}
    for warning in source_metadata.get("enrichment_warnings", []):
        quality.setdefault("warnings", []).append(f"選配市場背景資料未取得：{warning}")
    # Intraday probability keeps its own nearest-active-expiry semantics and
    # sees the complete chain even when structural analytics are scoped.
    intraday = build_intraday_outlook(full_active_normalized, full_levels, intraday_params, full_exposure)
    oi_profile = build_oi_profile(
        normalized,
        context={"intraday_outlook": intraday,
                 "earnings": options_intelligence.get("earnings", {})})
    options_intelligence["oi_structure"] = oi_profile
    computed = evaluated_at or normalized["timestamp"]
    if isinstance(computed, datetime):
        computed = computed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    result = {
        "schema_version": "2.0",
        "symbol": normalized["symbol"],
        # 跨市場命名空間:同一代碼可能存在於多個市場(Wave 端以此為主鍵)
        "instrument_id": f"{normalized['market']}:{normalized['symbol']}",
        "market": normalized["market"],
        "dte_scope": resolved_dte_scope,
        "dte_buckets": dte_bucket_summary,
        "underlying_price": normalized["underlying_price"],
        "timestamp": normalized["timestamp"],
        "provenance": {
            "source": source_name,
            "source_timestamp": normalized["timestamp"],
            "computed_at": computed,
            "analysis_mode": "live" if evaluated_at is not None else "snapshot",
            "engine": "options-intelligence",
            "analysis_price": source_metadata.get("analysis_price"),
            "source_metadata": source_metadata,
        },
        "data_quality": quality,
        "summary": summary,
        "intraday_outlook": intraday,
        "metrics": metrics,
        "exposure": exposure,
        "options_intelligence": options_intelligence,
        "levels": levels,
        "oi_profile": oi_profile,
        "matrix": matrix,
        "signals": signals,
        "assumptions_and_limits": [
            exposure.get("assumptions"),
            f"結構分析 DTE scope：{resolved_dte_scope['label']}；日內概率模型使用完整 active chain。",
            "日內概率來自可重現的模型路徑，不代表保證或交易建議",
            "免費/延遲資料源的時間戳與缺漏會明確反映在 data_quality",
            intraday.get("session", {}).get("calendar_limit"),
        ],
    }
    if playbook_request:
        result["strategy_plan"] = plan_strategy(
            normalized,
            **playbook_request,
            market_context={
                "volatility_regime": summary["volatility_regime"],
                "vix": normalized.get("context", {}).get("vix"),
                "data_quality": quality,
                "source_metadata": source_metadata,
            },
        )
    if pit_episode_store_path is not None:
        from options_research import OptionsPITEpisodeStore, capture_options_episode
        store = OptionsPITEpisodeStore(pit_episode_store_path)
        captured = capture_options_episode(result, store)
        result["options_intelligence"].setdefault("forward_options", {})[
            "episode_store"] = {
                "status": "CAPTURED", "path": str(pit_episode_store_path),
                "record_id": captured["record_id"],
            }
    return result


def run(input_path: Path) -> dict:
    with open(input_path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    return run_from_raw(raw)


def _fetch_standardized(symbol: str, source: str) -> dict:
    """依 source 抓即時資料並轉成標準 schema，不跑分析流程"""
    if source == "ibkr":
        from data_sources.ibkr import fetch_and_convert as ibkr_fetch  # noqa: E402
        from data_sources.cboe import fetch_and_convert as cboe_fetch  # noqa: E402
        try:
            return ibkr_fetch(symbol)
        except Exception as exc:
            result = cboe_fetch(symbol)
            result.setdefault("source_metadata", {})["fallback_from_ibkr"] = str(exc)
            return result
    elif source == "cboe":
        from data_sources.cboe import fetch_and_convert  # noqa: E402
    elif source == "deribit":
        from data_sources.deribit import fetch_and_convert  # noqa: E402
    elif source == "okx":
        from data_sources.okx import fetch_and_convert  # noqa: E402
    elif source == "taifex":
        from data_sources.taifex import fetch_and_convert  # noqa: E402
    elif source == "hkex":
        from data_sources.hkex import fetch_and_convert  # noqa: E402
    elif source == "futu":
        from data_sources.futu_hk import fetch_and_convert  # noqa: E402
    elif source == "sina":
        from data_sources.sina_cn import fetch_and_convert  # noqa: E402
    else:
        raise ValueError(
            f"未支援的資料源: {source}"
            "（目前支援 'ibkr' / 'cboe' / 'deribit' / 'okx' / 'taifex' / 'hkex' / 'futu' / 'sina'；"
            "krx/jpx/eurex 為已預留接口的 stub，見 src/data_sources/ 對應檔案）")

    return fetch_and_convert(symbol)


def _attach_realized_history(
    raw: dict, symbol: str, source: str, history_cache: dict | None = None,
) -> dict:
    """Best-effort daily-close enrichment for realized volatility."""
    if source not in {"cboe", "futu", "okx", "deribit"}:
        return raw
    from market_calendar import session_status  # noqa: E402
    from market_history import (  # noqa: E402
        fetch_deribit_history,
        fetch_okx_history,
        fetch_yahoo_history,
        realized_close_context,
    )

    fetcher = {
        "cboe": fetch_yahoo_history,
        "futu": fetch_yahoo_history,
        "okx": fetch_okx_history,
        "deribit": fetch_deribit_history,
    }[source]
    metadata = raw.setdefault("source_metadata", {})
    try:
        history = fetcher(symbol, "1d")
        if history_cache is not None:
            history_cache[(source, symbol.upper(), "1d")] = history
        state = session_status(raw["timestamp"], raw.get("market", "US_EQUITY"))["state"]
        include_as_of_date = raw.get("market") != "CRYPTO" and state == "closed"
        closes, close_metadata = realized_close_context(
            history,
            raw.get("market", "US_EQUITY"),
            raw["timestamp"],
            include_as_of_date=include_as_of_date,
        )
        metadata["realized_close_history"] = close_metadata
        if len(closes) >= 3:
            raw["realized_closes"] = closes
    except (RuntimeError, ValueError, KeyError) as exc:
        metadata["realized_close_history"] = {
            "status": "unavailable",
            "source": source,
            "reason": str(exc),
            "analysis_price_isolated": True,
        }
        metadata.setdefault("enrichment_warnings", []).append(
            f"realized volatility history: {exc}")
    return raw


def _attach_market_liquidity(
    raw: dict, symbol: str, source: str, history_cache: dict | None = None,
) -> dict:
    """Best-effort ADV and executable-depth enrichment for the hedge market."""
    if source not in {"cboe", "futu", "okx", "deribit"}:
        return raw
    from liquidity import average_daily_dollar_volume, hedge_instrument  # noqa: E402

    metadata = raw.setdefault("source_metadata", {})
    hedge = hedge_instrument(symbol, source)
    try:
        if source in {"cboe", "futu"}:
            from market_calendar import session_status  # noqa: E402
            from market_history import fetch_yahoo_history  # noqa: E402

            cache_key = (source, hedge["symbol"].upper(), "1d")
            history = (history_cache or {}).get(cache_key)
            if history is None:
                history = fetch_yahoo_history(hedge["symbol"], "1d")
            state = session_status(raw["timestamp"], raw.get("market", "US_EQUITY"))["state"]
            adv = average_daily_dollar_volume(
                history, raw["timestamp"], include_as_of_date=state == "closed")
            raw["market_liquidity"] = {
                "status": "adv_only" if adv.get("status") == "available" else "partial",
                "hedge_instrument": hedge["symbol"],
                "hedge_instrument_kind": hedge["kind"],
                "hedge_instrument_is_proxy": hedge["is_proxy"],
                "average_daily_dollar_volume_20d": adv.get(
                    "average_daily_dollar_volume_20d"),
                "adv_metadata": adv,
                "order_book_status": "data_required",
                "order_book_reason": "目前使用 Yahoo 日線補充 ADV；未將 Futu/Cboe Level 2 簿深納入此分析。",
            }
        elif source == "okx":
            from data_sources.market_liquidity import fetch_okx_market_liquidity  # noqa: E402
            raw["market_liquidity"] = fetch_okx_market_liquidity(
                symbol, raw["timestamp"])
        else:
            from data_sources.market_liquidity import fetch_deribit_market_liquidity  # noqa: E402
            raw["market_liquidity"] = fetch_deribit_market_liquidity(
                symbol, raw["timestamp"])
        metadata["market_liquidity"] = {
            key: value for key, value in raw["market_liquidity"].items()
            if key not in {"bid_levels", "ask_levels"}
        }
    except (RuntimeError, ValueError, KeyError, OSError) as exc:
        raw["market_liquidity"] = {
            "status": "unavailable",
            "hedge_instrument": hedge["symbol"],
            "hedge_instrument_kind": hedge["kind"],
            "hedge_instrument_is_proxy": hedge["is_proxy"],
            "reason": str(exc),
        }
        metadata["market_liquidity"] = raw["market_liquidity"]
        metadata.setdefault("enrichment_warnings", []).append(
            f"market liquidity: {exc}")
    return raw


def _attach_trade_provider(raw: dict, symbol: str, trade_provider: str | None) -> dict:
    """Best-effort role-specific trade enrichment without changing chain source."""
    if not trade_provider:
        return raw
    provider = trade_provider.strip().lower()
    roles = raw.setdefault("provider_roles", {})
    if provider != "thetadata":
        raise ValueError(f"未支援的 trade provider: {trade_provider}")
    if raw.get("market") != "US_EQUITY":
        roles["trades"] = {"provider": provider, "status": "UNAVAILABLE", "mode": "MARKET_UNSUPPORTED"}
        raw.setdefault("source_metadata", {}).setdefault("enrichment_warnings", []).append(
            f"trade provider {provider} only supports US equity options in this integration")
        return raw
    from data_sources.thetadata import fetch_and_enrich  # noqa: E402
    source_date = str((raw.get("source_metadata") or {}).get("source_timestamp_raw")
                      or raw.get("timestamp") or "")[:10]
    try:
        trades = fetch_and_enrich(
            symbol, expiration="*", strike="*", right="both", date_value=source_date)
        raw["trades"] = trades
        roles["trades"] = {
            "provider": "thetadata", "status": "AVAILABLE", "mode": "TRADE_PLUS_PRIOR_NBBO"}
    except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
        raw["trades"] = []
        roles["trades"] = {
            "provider": "thetadata", "status": "UNAVAILABLE", "mode": "PROVIDER_ERROR"}
        raw.setdefault("source_metadata", {}).setdefault("enrichment_warnings", []).append(
            f"ThetaData trade tape unavailable: {exc}")
    return raw


def run_live(
    symbol: str,
    source: str | None = None,
    cross_check: bool = False,
    dealer_position_model: str | None = None,
    playbook_request: dict | None = None,
    trade_provider: str | None = None,
    dte_scope: dict | str | None = None,
    pit_episode_store_path: str | Path | None = None,
) -> dict:
    """
    即時抓真實資料源並跑完整流程。支援的 source：
    - "cboe"：Cboe 延遲報價 API（美股/ETF 期權，免金鑰）
    - "deribit"：Deribit 公開 API（BTC/ETH 加密期權，即時、免金鑰）
    - "okx"：OKX 公開 API（BTC/ETH 加密期權，即時、免金鑰，greeks 原生提供）
    - "taifex"：臺灣期交所 MIS 行情（台指選擇權 TXO 等，免金鑰；盤中即時、
      收盤後為收盤快照，IV 由 adapter 反推）
    - "hkex"：港交所每日衍生品報告（恒指期權 HSI，免金鑰；EOD，官方提供 IV%，
      標的價以近月期貨結算價代理）
    - "futu"：Futu OpenD 港股個股期權即時 LV1 快照（例如 9988.HK；需本機 OpenD）
    - "sina"：新浪行情源（中國 ETF 期權，代碼如 510300/510050，免金鑰；
      近即時快照，IV 由 adapter 反推，非官方接口）

    cross_check=True 時（僅加密資料源），額外抓另一家加密交易所的資料做
    IV 交叉驗證（deribit <-> okx），結果放進輸出的 "cross_check" 區塊。
    """
    if source is None:
        suggestion = recommended_source(symbol)
        source = default_options_source() if suggestion == "cboe" else suggestion
    symbol, source = validate_source_symbol(symbol, source)
    raw = _fetch_standardized(symbol, source)
    if raw.get("source_metadata", {}).get("fallback_from_ibkr"):
        raw["source"] = "cboe"
    else:
        raw["source"] = source
    raw = _attach_trade_provider(raw, symbol, trade_provider)
    history_cache = {}
    raw = _attach_realized_history(raw, symbol, raw["source"], history_cache)
    raw = _attach_market_liquidity(raw, symbol, raw["source"], history_cache)
    if not raw.get("realized_closes"):
        fallback_window = 30 if raw.get("market") == "CRYPTO" else 20
        closes = load_realized_closes(
            symbol, ROOT_DIR / "snapshots", max_sessions=fallback_window + 1)
        previous_close = (raw.get("session") or {}).get("previous_close")
        if raw.get("market") != "CRYPTO" and isinstance(previous_close, (int, float)) and previous_close > 0:
            if not closes or abs(closes[-1] - previous_close) > 1e-12:
                closes.append(float(previous_close))
        if closes:
            raw["realized_closes"] = closes[-(fallback_window + 1):]
            raw.setdefault("source_metadata", {})["realized_close_history"] = {
                "status": "available" if len(raw["realized_closes"]) >= 3 else "insufficient_history",
                "source": "local_snapshots",
                "source_label": "本地日終快照與前收",
                "observations": len(raw["realized_closes"]),
                "return_count": max(0, len(raw["realized_closes"]) - 1),
                "target_return_window": fallback_window,
                "periods_per_year": 365 if raw.get("market") == "CRYPTO" else 252,
                "minimum_for_rv": 3,
                "analysis_price_isolated": True,
            }
    result = run_from_raw(
        raw, source=raw["source"], evaluated_at=datetime.now(timezone.utc),
        dealer_position_model=dealer_position_model,
        playbook_request=playbook_request,
        dte_scope=dte_scope,
        pit_episode_store_path=pit_episode_store_path)
    from calibration import attach_post_close_review  # noqa: E402
    result = attach_post_close_review(result, ROOT_DIR / "calibration")

    if cross_check:
        crypto_peer = {"deribit": "okx", "okx": "deribit"}
        if source not in crypto_peer:
            raise ValueError(f"--cross-check 目前只支援加密資料源 deribit/okx，不支援 '{source}'")
        peer = crypto_peer[source]

        from data_sources.cross_check import cross_check_iv  # noqa: E402

        peer_raw = _fetch_standardized(symbol, peer)
        result["cross_check"] = cross_check_iv(raw, peer_raw, source, peer)

    return result


_USAGE = (
    "用法:\n"
    "  python main.py <本地JSON路徑>\n"
    "  python main.py --csv <本地CSV路徑> [--dealer-model ...]\n"
    "  python main.py --live <代碼> [--source ...] [--trade-provider thetadata] [--cross-check] [--snapshot]\n"
    "  python main.py --scan <清單名稱或逗號分隔的代碼> [--source ibkr|cboe|deribit|okx|taifex|hkex|futu|sina]\n"
    "  python main.py --flow <代碼> [--count N]     逐筆成交資金流分析（僅 Deribit 加密期權）\n"
    "  python main.py --positioning <市場> [--symbol 代碼] [--input CSV] [--market-cap USD] [--no-fetch]\n"
    "  python main.py --diff <代碼>                 快照時間序列比對（先用 --snapshot/--scan 累積快照）\n"
    "  python main.py --similar <代碼> [--top N]    結構指紋歷史相似度 + 自身歷史分位數（需快照序列）\n"
    "  python main.py --calibrate <JSON或JSONL>      回測覆蓋率、Brier score 與分 regime 校準\n"
    "  python main.py --record-forecast <report.json> [--out forecast.json]  凍結待結算預測\n"
    "  python main.py --settle-forecast <forecast.json> --actual-close N --post-high N --post-low N [--out calibration/SYMBOL.jsonl]\n"
    "通用旗標: --dealer-model heuristic_dealer_long_call_short_put|unsigned_absolute_gamma|user_supplied_sign\n"
    "          --playbook long_call|protective_put|bullish_risk_reversal --capital N\n"
    "          [--underlying-units N] [--contracts N] [--target-dte N]\n"
    "          --export-dir <目錄>  同時匯出 JSON/CSV/HTML\n"
    "範例:\n"
    "  python main.py --live AAPL\n"
    "  python main.py --live BTC --source deribit --cross-check --with-flow --snapshot\n"
    "  python main.py --live TXO --source taifex\n"
    "  python main.py --live HSI --source hkex\n"
    "  python main.py --live 9988.HK --source futu\n"
    "  python main.py --live 510300 --source sina\n"
    "  python main.py --scan sox\n"
    "  python main.py --scan BTC,ETH --source deribit\n"
    "  python main.py --flow BTC\n"
    "  python main.py --positioning US_EQUITY --symbol SPX --market-cap 60000000000000\n"
    "  python main.py --positioning KR_EQUITY --input examples/positioning_import_template.csv --no-fetch\n"
    "  python main.py --diff BTC"
)


def _parse_source_flag(args: list) -> str:
    """從 CLI 參數解析 --source，預設依開盤時間動態決定"""
    if "--source" not in args:
        if len(args) >= 2 and args[0] == "--live":
            suggestion = recommended_source(args[1])
            if suggestion != "cboe":
                return suggestion
        return default_options_source()
    idx = args.index("--source")
    if idx + 1 >= len(args):
        print(_USAGE, file=sys.stderr)
        sys.exit(1)
    return args[idx + 1]


def _flag_value(args: list, name: str):
    if name not in args:
        return None
    index = args.index(name)
    if index + 1 >= len(args):
        raise ValueError(f"{name} 缺少值")
    return args[index + 1]


def _maybe_export(args: list, result: dict):
    directory = _flag_value(args, "--export-dir")
    if directory:
        from exporters import write_export_bundle  # noqa: E402
        paths = write_export_bundle(result, Path(directory))
        print(f"匯出完成: {json.dumps(paths, ensure_ascii=False)}", file=sys.stderr)


def _playbook_request(args: list) -> dict | None:
    playbook = _flag_value(args, "--playbook")
    if not playbook:
        return None
    capital = _flag_value(args, "--capital")
    if capital is None:
        raise ValueError("--playbook 必須同時提供 --capital")
    request = {
        "playbook": playbook,
        "capital": float(capital),
        "underlying_units": float(_flag_value(args, "--underlying-units") or 0),
    }
    contracts = _flag_value(args, "--contracts")
    target_dte = _flag_value(args, "--target-dte")
    if contracts is not None:
        request["quantity"] = int(contracts)
    if target_dte is not None:
        request["target_dte"] = int(target_dte)
    return request


def main():
    sys.stdout.reconfigure(encoding="utf-8")

    args = sys.argv[1:]
    if args and args[0] == "--positioning":
        if len(args) < 2 or args[1].startswith("--"):
            print(_USAGE, file=sys.stderr)
            sys.exit(1)
        from positioning_service import build_market_positioning  # noqa: E402
        market_cap = _flag_value(args, "--market-cap")
        result = build_market_positioning(
            args[1],
            _flag_value(args, "--symbol"),
            csv_path=_flag_value(args, "--input"),
            market_cap_usd=float(market_cap) if market_cap is not None else None,
            fetch_public="--no-fetch" not in args,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif args and args[0] == "--csv":
        if len(args) < 2:
            print(_USAGE, file=sys.stderr)
            sys.exit(1)
        from data_sources.local_csv import load_csv  # noqa: E402
        raw = load_csv(args[1])
        result = run_from_raw(
            raw, source="local_csv",
            dealer_position_model=_flag_value(args, "--dealer-model"),
            playbook_request=_playbook_request(args))
        _maybe_export(args, result)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif args and args[0] == "--live":
        if len(args) < 2 or args[1].startswith("--"):
            print(_USAGE, file=sys.stderr)
            sys.exit(1)
        symbol = args[1]
        source = _parse_source_flag(args)
        result = run_live(
            symbol, source=source, cross_check="--cross-check" in args,
            dealer_position_model=_flag_value(args, "--dealer-model"),
            playbook_request=_playbook_request(args),
            trade_provider=_flag_value(args, "--trade-provider"))

        if "--with-flow" in args:
            # 逐筆成交資金流（taker 方向/大宗標記），目前僅 Deribit 提供公開逐筆接口
            if source != "deribit":
                print("--with-flow 目前只支援 --source deribit", file=sys.stderr)
                sys.exit(1)
            from data_sources.deribit_trades import fetch_and_convert as fetch_trades  # noqa: E402
            from flow import aggregate_flow  # noqa: E402
            result["flow"] = aggregate_flow(fetch_trades(symbol))

        if "--snapshot" in args:
            path = save_snapshot(result, ROOT_DIR / "snapshots")
            print(f"快照已存到: {path}", file=sys.stderr)

        _maybe_export(args, result)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif args and args[0] == "--flow":
        if len(args) < 2 or args[1].startswith("--"):
            print(_USAGE, file=sys.stderr)
            sys.exit(1)
        count = int(args[args.index("--count") + 1]) if "--count" in args else 1000
        from data_sources.deribit_trades import fetch_and_convert as fetch_trades  # noqa: E402
        from flow import aggregate_flow  # noqa: E402
        print(json.dumps(aggregate_flow(fetch_trades(args[1], count=count)),
                         indent=2, ensure_ascii=False))
    elif args and args[0] == "--similar":
        if len(args) < 2 or args[1].startswith("--"):
            print(_USAGE, file=sys.stderr)
            sys.exit(1)
        top_n = int(args[args.index("--top") + 1]) if "--top" in args else 5
        from fingerprint import find_similar, historical_context  # noqa: E402
        report = {
            "similar": find_similar(args[1].upper(), ROOT_DIR / "snapshots", top_n=top_n),
            "historical_context": historical_context(args[1].upper(), ROOT_DIR / "snapshots"),
        }
        print(json.dumps(report, indent=2, ensure_ascii=False))
    elif args and args[0] == "--diff":
        if len(args) < 2 or args[1].startswith("--"):
            print(_USAGE, file=sys.stderr)
            sys.exit(1)
        report = analyze_series(args[1].upper(), ROOT_DIR / "snapshots")
        print(json.dumps(report, indent=2, ensure_ascii=False))
    elif args and args[0] == "--scan":
        if len(args) < 2 or args[1].startswith("--"):
            print(_USAGE, file=sys.stderr)
            sys.exit(1)
        source = _parse_source_flag(args)
        tickers = resolve_ticker_list(args[1], CONFIG_DIR)
        scan_result = run_scan(
            tickers, lambda symbol: run_live(symbol, source=source), ROOT_DIR / "snapshots"
        )
        print(format_scan_table(scan_result["ranked"], scan_result["failed"]))
        print(f"\n快照已存到: {scan_result['snapshot_path']}")
    elif args and args[0] == "--calibrate":
        if len(args) < 2:
            print(_USAGE, file=sys.stderr)
            sys.exit(1)
        from calibration import calibrate_file  # noqa: E402
        print(json.dumps(calibrate_file(Path(args[1])), indent=2, ensure_ascii=False))
    elif args and args[0] == "--record-forecast":
        if len(args) < 2:
            print(_USAGE, file=sys.stderr)
            sys.exit(1)
        from calibration import observation_from_report, write_observation  # noqa: E402
        report_path = Path(args[1])
        report = json.loads(report_path.read_text(encoding="utf-8"))
        observation = observation_from_report(report)
        output = Path(_flag_value(args, "--out") or report_path.with_name(f"{report_path.stem}-forecast.json"))
        write_observation(output, observation)
        print(json.dumps({"forecast": observation, "written_to": str(output)}, indent=2, ensure_ascii=False))
    elif args and args[0] == "--settle-forecast":
        if len(args) < 2:
            print(_USAGE, file=sys.stderr)
            sys.exit(1)
        from calibration import settle_observation, write_observation  # noqa: E402
        forecast_path = Path(args[1])
        observation = json.loads(forecast_path.read_text(encoding="utf-8"))
        actual_close = float(_flag_value(args, "--actual-close"))
        post_high = float(_flag_value(args, "--post-high"))
        post_low = float(_flag_value(args, "--post-low"))
        settled = settle_observation(
            observation, actual_close=actual_close,
            post_forecast_high=post_high, post_forecast_low=post_low)
        default_output = ROOT_DIR / "calibration" / f"{settled.get('symbol', 'UNKNOWN').upper()}.jsonl"
        output = Path(_flag_value(args, "--out") or default_output)
        write_observation(output, settled, append=True)
        print(json.dumps({"settled": settled, "appended_to": str(output)}, indent=2, ensure_ascii=False))
    else:
        input_path = Path(args[0]) if args else ROOT_DIR / "examples" / "scene_normal.json"
        with open(input_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        result = run_from_raw(
            raw,
            dealer_position_model=_flag_value(args, "--dealer-model"),
            playbook_request=_playbook_request(args),
        )
        _maybe_export(args, result)
        print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
