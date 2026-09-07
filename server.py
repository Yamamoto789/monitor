"""
server.py
---------
HTTP API 層:把 Monitor 引擎包成可直接拉取的服務。只用 Python 標準庫
(http.server),無任何額外依賴;引擎保持獨立服務,不接 Wave 源碼
(符合 CLAUDE.md 的範圍約束——這是 API 包裝,不是前端 UI)。

端點(全部 GET,回 JSON,含 CORS 頭):
  /health                                        存活探測
  /api/options/intelligence?symbol=BTC&source=deribit   完整分析結果
      (與 viz/build_viz.py 的 window.__OPTIONS_DATA__ 同構——前端契約早已對齊)
  /api/options/dte-scenarios?symbol=SPX&source=cboe&dte_bucket=0&hours=1,6,24
                                                       DTE 範圍的時間衰減情境
  /api/options/levels?symbol=&source=            只取 levels[] 關鍵價位(輕量)
  /api/options/fingerprint?symbol=&source=       當前結構指紋 + 相對自身歷史分位數
  /api/options/similar?symbol=&top=5             歷史相似結構(讀快照序列,不打外部 API)
  /api/options/diff?symbol=                      快照時間序列比對(同 --diff)
  /api/options/forecast?symbol=&source=           下載待事後結算的預測觀測 JSON
  /api/options/market-history?symbol=&source=&timeframe=1d  4H/1D/1W OHLC 行情回顧
  /api/options/positioning?market=US_EQUITY&symbol=SPX     跨參與者資金流與去槓桿背景
  /api/options/leverage-series?market=KR_EQUITY             韓國散戶槓桿歷史圖表資料
  /api/options/leverage-series?market=US_EQUITY&symbol=SPX  美國融資與 TFF 歷史圖表資料
  /api/options/mechanical-flow?symbol=SPX                  CTA、Momentum、流動性與價格去槓桿代理
  /api/options/macro-liquidity?fetch=true                  宏觀流動性、融資壓力與獨立複合分數
  /api/v1/leverage/summary                                版本化槓桿摘要
  /api/v1/leverage/single-stock-etf?underlying=NVDA       單股槓桿 ETF 表格／詳情
  /api/v1/leverage/single-stock-etf/series?underlying=NVDA  PIT 歷史
  /api/v1/leverage/health                                 資料覆蓋與時效
  /api/market-structure/summary?market=US_EQUITY&symbol=AAPL  coverage-aware 市場結構
  /api/market-structure/channels?market=US_EQUITY             渠道矩陣
  /api/market-structure/channel/{channel_id}                  單一渠道細節

頁面:
  /monitor, /, /leverage                           資金與宏觀監控工作區

緩存:進程內 TTL 緩存,按資料源設不同時效(config/server_params.json)——
EOD 源(hkex)緩存數小時,即時源(deribit/taifex)緩存數分鐘,
避免 Wave 高頻輪詢時把免費公開 API 打爆。

用法:
    python server.py                 # 讀 config 的 host/port(預設 127.0.0.1:8788)
    python server.py --port 9000
    python server.py --host 0.0.0.0  # 僅在受防火牆/反向代理保護的部署環境使用
"""

import json
import hashlib
import os
import re
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR / "src"))

from market_hours import default_options_source  # noqa: E402

CONFIG_DIR = ROOT_DIR / "config"
SNAPSHOTS_DIR = ROOT_DIR / "snapshots"
CALIBRATION_DIR = ROOT_DIR / "calibration"
VIZ_DIR = ROOT_DIR / "viz"
MONITOR_APP_PATH = VIZ_DIR / "monitor.html"
VIZ_ASSETS = {
    "/viz/shared_dashboard.css": VIZ_DIR / "shared_dashboard.css",
    "/viz/shared_dashboard.js": VIZ_DIR / "shared_dashboard.js",
    "/viz/app_boot.js": VIZ_DIR / "app_boot.js",
}
DEMO_PATH = ROOT_DIR / "examples" / "unified_dashboard_demo.json"
INTRADAY_ARCHIVE_DIR = SNAPSHOTS_DIR / "_latest_intraday"
DISK_CACHE_DIR = SNAPSHOTS_DIR / "_api_cache"

_cache = {}
_cache_lock = threading.Lock()


def load_server_params() -> dict:
    with open(CONFIG_DIR / "server_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


def _cache_ttl(source: str, params: dict) -> int:
    ttls = params["cache_ttl_seconds"]
    return ttls.get(source, ttls["default"])


def _scope_cache_identity(scope) -> str:
    """Stable filesystem/hash identity for an options DTE scope."""
    if scope is None or scope == "":
        return "all"
    canonical = json.dumps(scope, sort_keys=True, separators=(",", ":"), default=str) if isinstance(scope, dict) else str(scope)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _attach_current_session(result: dict, observed_at: datetime | None = None) -> dict:
    """Refresh request-time exchange state without rewriting snapshot state."""
    from market_calendar import session_status

    current_session_at = observed_at or datetime.now(timezone.utc)
    result["current_session"] = {
        **session_status(current_session_at, result.get("market", "US_EQUITY")),
        "observed_at": current_session_at.astimezone(timezone.utc).isoformat().replace(
            "+00:00", "Z"),
    }
    return result


def options_cache_key(symbol: str, as_of: str, providers: list[str] | tuple[str, ...],
                      snapshot_version: str, dealer_model: str | None = None,
                      dte_scope=None) -> tuple:
    """Detailed immutable cache identity for one analytics snapshot."""
    return ("options-snapshot", symbol.upper(), as_of, tuple(sorted(set(providers))),
            snapshot_version, dealer_model or "default", _scope_cache_identity(dte_scope))


def _disk_cache_path(symbol: str, source: str, dealer_model: str | None,
                     trade_provider: str | None, cache_dir: Path = DISK_CACHE_DIR,
                     dte_scope=None) -> Path:
    scope_identity = _scope_cache_identity(dte_scope)
    identity = "__".join((source, symbol.upper(), dealer_model or "default",
                          trade_provider or "no-trade-provider", scope_identity))
    safe_identity = re.sub(r"[^A-Za-z0-9_.-]+", "_", identity)
    return cache_dir / f"{safe_identity}.json"


def _load_disk_cache(symbol: str, source: str, dealer_model: str | None,
                     trade_provider: str | None, ttl: int,
                     cache_dir: Path = DISK_CACHE_DIR, dte_scope=None) -> dict | None:
    """Reuse a recent complete result after a server restart."""
    path = _disk_cache_path(symbol, source, dealer_model, trade_provider, cache_dir, dte_scope)
    try:
        age = time.time() - path.stat().st_mtime
        if age < 0 or age >= ttl:
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def _save_disk_cache(result: dict, symbol: str, source: str, dealer_model: str | None,
                     trade_provider: str | None, cache_dir: Path = DISK_CACHE_DIR,
                     dte_scope=None) -> None:
    """Persist the API result atomically so cold starts can avoid a provider round-trip."""
    path = _disk_cache_path(symbol, source, dealer_model, trade_provider, cache_dir, dte_scope)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f".{threading.get_ident()}.tmp")
        temporary.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
    except (OSError, TypeError, ValueError):
        # Disk caching is an optimization; a read-only or full disk must not fail analysis.
        return


def _unavailable_demo_options_envelope(result: dict) -> dict:
    from options_methodology import DEFINITIONS
    as_of = result.get("timestamp")
    replay_provider = "FIXTURE / REPLAY"
    available_roles = {"chain", "quotes", "open_interest", "underlying"}
    roles = {
        role: {"provider": replay_provider if role in available_roles else None,
               "status": "AVAILABLE" if role in available_roles else "UNAVAILABLE",
               "mode": "FIXTURE / REPLAY" if role in available_roles else None}
        for role in ("chain", "quotes", "trades", "open_interest", "underlying",
                     "open_close", "corporate_actions", "earnings_calendar",
                     "consensus", "peer")
    }
    exposure = result.get("exposure") or {}
    profile = result.get("oi_profile") or {}
    metrics = result.get("metrics") or {}
    skew_nodes = []
    for index, row in enumerate(metrics.get("skew_by_expiration") or []):
        call_skew = row.get("call_skew")
        put_skew = row.get("put_skew")
        skew_nodes.append({
            "expiration": row.get("expiration"), "dte": index + 1,
            "atm_iv": row.get("atm_iv"),
            "rr25": call_skew - put_skew
            if isinstance(call_skew, (int, float)) and isinstance(put_skew, (int, float)) else None,
            "bf25": (call_skew + put_skew) / 2
            if isinstance(call_skew, (int, float)) and isinstance(put_skew, (int, float)) else None,
        })
    levels = result.get("levels") or []
    wall = lambda kind: next((row.get("price") for row in levels if row.get("type") == kind), None)
    replay_horizons = {}
    horizon_scopes = {"TACTICAL": (0, 7, .03), "SWING": (8, 45, .10),
                      "STRUCTURAL": (0, 365, .25)}
    spot = float(result.get("underlying_price") or 0)
    for name, (minimum_dte, maximum_dte, move) in horizon_scopes.items():
        replay_horizons[name] = {
            **deepcopy(profile), "horizon": name, "status": "AVAILABLE",
            "minimum_dte": minimum_dte, "maximum_dte": maximum_dte,
            "expiry_scope": "FIXTURE_REPLAY_SCOPE",
            "reachability": {"method": "FIXTURE_REPLAY_BAND",
                             "low": spot * (1 - move), "high": spot * (1 + move),
                             "move_pct": move, "is_predictive_probability": False},
            "primary_put_wall": profile.get("primary_put_wall"),
            "primary_call_wall": profile.get("primary_call_wall"),
            "put_zones": [], "call_zones": [], "secondary_put_zones": [],
            "secondary_call_zones": [], "oi_observation_date": profile.get("as_of_date"),
            "oi_available_at": as_of, "pit_status": "FIXTURE_REPLAY",
            "limitation": "FIXTURE / REPLAY only; OI is inventory, not current flow.",
        }
    replay_profile = {**deepcopy(profile), "horizons": replay_horizons,
                      "default_horizon": "TACTICAL"}

    def capability(status, role, reason=None, coverage=None):
        provider = replay_provider if status in {"AVAILABLE", "PARTIAL"} else None
        return {"status": status, "reason": reason, "provider": provider,
                "coverage": coverage, "as_of": as_of,
                "available_at": as_of if provider else None}

    capabilities = {
        "volatility_surface": capability("AVAILABLE", "chain", coverage=1.0),
        "listed_term_structure": capability("AVAILABLE", "chain", coverage=1.0),
        "constant_maturity_volatility": capability(
            "NOT_IMPLEMENTED", "chain", "Replay has listed expiries only.", 0.0),
        "skew_surface": capability("AVAILABLE", "chain", coverage=1.0),
        "rr25_history": capability("INSUFFICIENT_HISTORY", "chain", "Replay is one PIT session.", 0.0),
        "oi_profile": capability("AVAILABLE", "open_interest", coverage=1.0),
        "oi_wall": capability("AVAILABLE", "open_interest", coverage=1.0),
        "oi_history": capability("INSUFFICIENT_HISTORY", "open_interest", "Replay is one OI session.", 0.0),
        "oi_gex": capability("AVAILABLE", "open_interest", coverage=1.0),
        "volume_gex": capability("PROVIDER_REQUIRED", "trades", "Requires Trade + prior NBBO feed.", 0.0),
        "dealer_directionalized_gex": capability("PROVIDER_REQUIRED", "trades", "Requires classified trade side.", 0.0),
        "premium_flow": capability("PROVIDER_REQUIRED", "trades", "Requires Trade + prior NBBO feed.", 0.0),
        "classified_aggressor_flow": capability("PROVIDER_REQUIRED", "trades", "Requires an options trade tape.", 0.0),
        "trade_intent": capability("PROVIDER_REQUIRED", "trades", "Requires an options trade tape.", 0.0),
        "open_close": capability("PROVIDER_REQUIRED", "open_close", "Requires Buy/Sell + Open/Close feed.", 0.0),
        "earnings_calendar": capability("PROVIDER_REQUIRED", "earnings_calendar", "Scheduled earnings provider unavailable.", 0.0),
        "earnings_event_pricing": capability("PROVIDER_REQUIRED", "earnings_calendar", "Scheduled earnings provider unavailable.", 0.0),
        "historical_earnings": capability("UNAVAILABLE", "earnings_calendar", "Replay has no earnings history.", 0.0),
        "consensus": capability("PROVIDER_REQUIRED", "consensus", "Consensus provider unavailable.", 0.0),
        "guidance": capability("UNAVAILABLE", "earnings_calendar", "Guidance unavailable.", 0.0),
        "peer_confirmation": capability("PROVIDER_REQUIRED", "peer", "PIT-aligned peer provider unavailable.", 0.0),
        "forward_options_iv": capability("UNAVAILABLE", "chain", "Replay has no long-dated chain.", 0.0),
        "forward_options_oi": capability("UNAVAILABLE", "open_interest", "Replay has no long-dated chain.", 0.0),
        "forward_options_directional": capability("PROVIDER_REQUIRED", "open_close", "Requires Buy/Sell + Open/Close feed.", 0.0),
        "options_breadth": capability("PROVIDER_REQUIRED", None, "Eligible sector options universe unavailable.", 0.0),
        "options_lead_days": capability("NOT_IMPLEMENTED", None, "No persisted PIT episode store.", 0.0),
    }
    capabilities.update({"chain_structure": capability("AVAILABLE", "chain", coverage=1.0),
                         "incremental_flow": capabilities["premium_flow"],
                         "directional_open_close": capabilities["open_close"],
                         "scheduled_event": capabilities["earnings_calendar"]})
    provider_health = {role: {
        "configured": role in available_roles, "connected": role in available_roles,
        "licensed": None, "last_successful_fetch": as_of if role in available_roles else None,
        "last_error": None if role in available_roles else "Provider not configured for replay.",
        "latest_data_as_of": as_of if role in available_roles else None,
        "received_at": as_of if role in available_roles else None, "latency": 0,
        "coverage": 1.0 if role in available_roles else 0.0,
        "provider": replay_provider if role in available_roles else None,
        "status": "AVAILABLE" if role in available_roles else "UNAVAILABLE",
    } for role in ("chain", "trade", "underlying", "daily_oi", "open_close",
                   "event", "consensus", "peer")}
    return {
        "schema_version": "options-intelligence/3.1", "as_of": as_of,
        "fetched_at": as_of, "data_mode": "PUBLIC_ACTIVITY_MODE",
        "provider_roles": roles, "contract_coverage": {"input_contract_count": 0,
            "eligible_contract_count": 0, "excluded_contract_count": 0, "exclusions": {}},
        "capabilities": capabilities, "provider_health": provider_health,
        "skew": {"status": "AVAILABLE", "expiry_nodes": skew_nodes,
                 "constant_maturity": {}, "rr25_history": {}, "relative_contexts": {}},
        "premium_flow": {"status": "UNAVAILABLE"},
        "trade_intent": {"status": "UNAVAILABLE", "groups": []},
        "positioning": {
            "oi_gex": {"status": "AVAILABLE",
                       "dealer_position_model": exposure.get("dealer_position_model"),
                       "by_strike": [{"strike": row.get("strike"),
                                      "gex_usd_per_pct": row.get("gex_usd_per_pct")}
                                     for row in exposure.get("gex_by_strike") or []]},
            "volume_gex": {"status": "PROVIDER_REQUIRED", "by_strike": []},
            "dealer_directionalized_gex": {"status": "PROVIDER_REQUIRED", "by_strike": []},
            "walls_and_magnets": {"put_wall": wall("oi_wall_put"),
                                   "call_wall": wall("oi_wall_call"),
                                   "gamma_magnet": max(
                                       exposure.get("gex_by_strike") or [],
                                       key=lambda row: abs(row.get("gex_usd_per_pct") or 0),
                                       default={}).get("strike"),
                                   "formal_calculation_strike_count": len(exposure.get("gex_by_strike") or [])},
            "sensitivity": {"gamma_flip_level": exposure.get("gamma_flip_level")}},
        "forward_options": {"status": "UNAVAILABLE", "regime": "UNAVAILABLE"},
        "earnings": {"status": "UNAVAILABLE", "consensus": {"status": "UNAVAILABLE"}},
        "methodology": DEFINITIONS,
        "oi_structure": replay_profile,
        "demo_limit": "FIXTURE / REPLAY only; no live production signal is implied.",
    }


def _source_for_query(query: dict) -> str:
    """Route distinctive markets by symbol; retain the dynamic US default."""
    explicit = query.get("source")
    if explicit:
        return explicit
    from source_compatibility import recommended_source
    suggestion = recommended_source(query["symbol"])
    return default_options_source() if suggestion == "cboe" else suggestion


def _intraday_archive_path(
    symbol: str, source: str, dealer_model: str | None, archive_dir: Path = INTRADAY_ARCHIVE_DIR,
) -> Path:
    """Return a stable, filesystem-safe path for the latest valid intraday model."""
    identity = "__".join((source, symbol.upper(), dealer_model or "default"))
    safe_identity = re.sub(r"[^A-Za-z0-9_.-]+", "_", identity)
    return archive_dir / f"{safe_identity}.json"


def save_latest_intraday_model(
    result: dict,
    source: str,
    dealer_model: str | None,
    archive_dir: Path = INTRADAY_ARCHIVE_DIR,
) -> bool:
    """Persist only a genuinely available model calculated during an open session."""
    outlook = result.get("intraday_outlook", {})
    session = outlook.get("session", {})
    if outlook.get("status") != "available" or session.get("state") != "open":
        return False
    if not outlook.get("cone") or not outlook.get("terminal_distribution"):
        return False
    payload = {
        "schema_version": "intraday-archive/1.0",
        "symbol": result.get("symbol"),
        "instrument_id": result.get("instrument_id"),
        "source": source,
        "dealer_model": dealer_model or "default",
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "report_timestamp": result.get("timestamp"),
        "underlying_price": result.get("underlying_price"),
        "data_quality_status": result.get("data_quality", {}).get("status"),
        "outlook": deepcopy(outlook),
    }
    path = _intraday_archive_path(
        str(result.get("symbol", "")), source, dealer_model, archive_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{threading.get_ident()}.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)
    return True


def attach_latest_intraday_model(
    result: dict,
    source: str,
    dealer_model: str | None,
    archive_dir: Path = INTRADAY_ARCHIVE_DIR,
) -> dict:
    """Attach the last open-session model without replacing current market status."""
    outlook = result.get("intraday_outlook", {})
    if outlook.get("status") == "available":
        return result
    path = _intraday_archive_path(
        str(result.get("symbol", "")), source, dealer_model, archive_dir)
    if not path.exists():
        outlook["historical_model"] = {
            "status": "not_saved",
            "message": (
                "尚未保存此標的的開盤期間有效模型；下一次開盤時計算成功後會自動保留。"
            ),
        }
        return result
    try:
        archived = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        outlook["historical_model"] = {
            "status": "unavailable",
            "message": f"最近有效模型存檔無法讀取：{exc}",
        }
        return result
    archived_outlook = archived.get("outlook", {})
    if archived_outlook.get("status") != "available":
        outlook["historical_model"] = {
            "status": "unavailable",
            "message": "最近模型存檔不是可用的開盤期間概率輸出。",
        }
        return result
    outlook["historical_model"] = {
        **archived,
        "status": "available",
        "is_historical": True,
        "warning": (
            "這是最近一次開盤期間保存的模型，不是目前休市狀態或下一交易日的即時預測。"
        ),
    }
    return result


def _closed_demo_result(result: dict) -> dict:
    """Create a deterministic settled-session demo for post-close UI review."""
    from calibration import observation_from_report, settle_observation, settled_review

    report = deepcopy(result)
    observation = observation_from_report(report)
    actual_close, actual_high, actual_low, previous_close = 6338.4, 6352.0, 6288.1, 6315.4
    settled = settle_observation(
        observation,
        actual_close=actual_close,
        post_forecast_high=actual_high,
        post_forecast_low=actual_low,
    )
    original = report.get("intraday_outlook", {})
    session = {
        **original.get("session", {}),
        "state": "closed",
        "session_date": "2026-07-16",
        "minutes_to_close": 0,
        "wall_clock_minutes_to_close": 0,
        "high": actual_high,
        "low": actual_low,
        "previous_close": previous_close,
    }
    change_points = actual_close - previous_close
    base_review = {
        "status": "close_only",
        "session_date": session["session_date"],
        "snapshot_timestamp": "2026-07-16T21:00:00Z",
        "actual": {
            "close": actual_close,
            "high": actual_high,
            "low": actual_low,
            "previous_close": previous_close,
            "change_points": round(change_points, 6),
            "change_percent": round(change_points / previous_close, 8),
            "source": "synthetic_post_close_demo",
            "label": "合成實際收盤",
        },
        "forecast": {"available": False, "status": "not_matched"},
    }
    report.update({
        "symbol": "SPX-CLOSED-DEMO",
        "instrument_id": "SPX-CLOSED-DEMO",
        "timestamp": base_review["snapshot_timestamp"],
        "underlying_price": actual_close,
    })
    closed_price = {
        "value": actual_close,
        "source_field": "demo.synthetic_close",
        "kind": "synthetic_post_close_demo",
        "timestamp": base_review["snapshot_timestamp"],
        "is_fallback": False,
        "intraday_eligible": False,
        "label": "合成實際收盤",
    }
    report.setdefault("provenance", {})["analysis_price"] = closed_price
    report.setdefault("data_quality", {})["analysis_price"] = closed_price
    report["intraday_outlook"] = {
        "status": "unavailable",
        "reason": "此示範快照所屬交易日已結束；改以快照日終回顧呈現實際結果與模型結算。",
        "session": session,
        "pivots": original.get("pivots", []),
        "model_validation": {"status": "not_run", "errors": []},
        "post_close_review": settled_review(settled, base_review),
    }
    return report


def get_intelligence(symbol: str, source: str, params: dict, dealer_model: str | None = None,
                     trade_provider: str | None = None, dte_scope=None) -> dict:
    """帶 TTL 緩存的完整分析(緩存鍵 = symbol+source)"""
    from source_compatibility import validate_source_symbol
    if dte_scope is not None:
        # Validate syntax before a potentially slow provider request.  The
        # fetched chain's market/timestamp is used for the authoritative
        # resolution inside run_from_raw.
        from dte import resolve_dte_scope
        resolve_dte_scope(dte_scope, as_of=datetime.now(timezone.utc), market="US_EQUITY")
    symbol, source = validate_source_symbol(symbol, source)
    key = ("options-latest", symbol.upper(), source, "options-analytics-snapshot/1.0",
           dealer_model or "default", trade_provider or "no-trade-provider",
           _scope_cache_identity(dte_scope))
    ttl = _cache_ttl(source, params)
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return _attach_current_session(hit[1])

    disk_hit = None if source == "demo" else _load_disk_cache(
        symbol, source, dealer_model, trade_provider, ttl, dte_scope=dte_scope)
    if disk_hit is not None:
        disk_hit = _attach_current_session(disk_hit)
        with _cache_lock:
            _cache[key] = (now + ttl, disk_hit)
        return disk_hit

    if source == "demo":
        result = json.loads(DEMO_PATH.read_text(encoding="utf-8"))
        result.setdefault("provenance", {})["analysis_mode"] = "FIXTURE / REPLAY"
        warnings = result.setdefault("data_quality", {}).setdefault("warnings", [])
        if not any("FIXTURE / REPLAY" in warning for warning in warnings):
            warnings.append("FIXTURE / REPLAY - Synthetic data; never live production data.")
        exposure = result.get("exposure", {})
        if "opex_rolloff" not in exposure:
            from exposure import build_opex_rolloff
            exposure["opex_rolloff"] = build_opex_rolloff(
                exposure.get("per_expiration", []),
                exposure.get("total_gex_usd_per_pct") or 0.0,
                exposure.get("dealer_position_model", "unsigned_absolute_gamma"),
            )
        result.setdefault("options_intelligence", _unavailable_demo_options_envelope(result))
        if dte_scope is not None:
            raise ValueError("DTE scope requires a raw contract chain; demo fixture has no contracts")
        if symbol.upper() == "SPX-CLOSED-DEMO":
            result = _closed_demo_result(result)
    else:
        from main import run_live  # 延遲 import,啟動快
        live_kwargs = {"source": source, "dealer_position_model": dealer_model,
                       "trade_provider": trade_provider}
        if dte_scope is not None:
            live_kwargs["dte_scope"] = dte_scope
        result = run_live(symbol, **live_kwargs)
    from calibration import attach_post_close_review
    result = attach_post_close_review(result, CALIBRATION_DIR)
    # A stale/settled snapshot must not make the dashboard claim that the
    # exchange is closed now.
    _attach_current_session(result)
    if source != "demo":
        if not save_latest_intraday_model(result, source, dealer_model):
            result = attach_latest_intraday_model(result, source, dealer_model)

    with _cache_lock:
        _cache[key] = (now + ttl, result)
        detailed_key = options_cache_key(
            symbol, result.get("timestamp") or "UNAVAILABLE",
            [source, *([trade_provider] if trade_provider else [])],
            result.get("options_intelligence", {}).get("shared_snapshot", {}).get(
                "schema_version", "options-analytics-snapshot/1.0"), dealer_model, dte_scope)
        _cache[detailed_key] = (now + ttl, result)
    if source != "demo":
        _save_disk_cache(result, symbol, source, dealer_model, trade_provider,
                         dte_scope=dte_scope)
    return result


# ---------------------------------------------------------------------------
# 各端點的處理邏輯(獨立函數,不綁 HTTP,方便直接調用測試)
# ---------------------------------------------------------------------------

def handle_intelligence(query: dict, params: dict) -> dict:
    args = (query["symbol"], _source_for_query(query), params, query.get("dealer_model"))
    from dte import query_dte_scope
    scope = query_dte_scope(query)
    kwargs = {"dte_scope": scope} if scope is not None else {}
    if query.get("trade_provider"):
        kwargs["trade_provider"] = query["trade_provider"]
    return get_intelligence(*args, **kwargs)


def handle_options_v1(query: dict, params: dict) -> dict:
    result = handle_intelligence(query, params)
    return {
        "schema_version": "options-api/1.0",
        "instrument_id": result.get("instrument_id"),
        "underlying_price": result.get("underlying_price"),
        "timestamp": result.get("timestamp"),
        "dte_scope": result.get("dte_scope"),
        "dte_buckets": result.get("dte_buckets"),
        "options_intelligence": result.get("options_intelligence", {}),
    }


def _options_section(query: dict, params: dict, key: str) -> dict:
    result = handle_options_v1(query, params)
    intelligence = result["options_intelligence"]
    return {name: result.get(name) for name in ("schema_version", "instrument_id", "timestamp", "dte_scope", "dte_buckets")} | {
        "data_mode": intelligence.get("data_mode"),
        "provider_roles": intelligence.get("provider_roles"),
        "methodology": intelligence.get("methodology"),
        key: intelligence.get(key, {}),
    }


def handle_options_v1_skew(query, params): return _options_section(query, params, "skew")
def handle_options_v1_flow(query, params): return _options_section(query, params, "premium_flow")
def handle_options_v1_positioning(query, params): return _options_section(query, params, "positioning")
def handle_options_v1_earnings(query, params): return _options_section(query, params, "earnings")


def _momentum_payload(query: dict, params: dict) -> dict:
    from cross_strategy import (build_momentum_cross_strategy_contract,
                                momentum_event_from_contract)
    mechanical = handle_mechanical_flow({"symbol": "SPX", **({"refresh": query["refresh"]} if query.get("refresh") else {})}, params)
    rotation = mechanical.get("momentum_rotation") or {}
    symbol = query.get("symbol", "").upper()
    if symbol:
        price = rotation.get("securities", {}).get(symbol) or {}
        forward = _options_section(query, params, "forward_options").get("forward_options")
        contract = build_momentum_cross_strategy_contract(
            underlying=symbol, sector=price.get("sector"), as_of=rotation.get("as_of"),
            price_momentum=price, forward_options=forward,
            leadership=(forward or {}).get("price_options_matrix"),
            breadth=rotation.get("rotation_summary"))
        contract["agent_event"] = momentum_event_from_contract(contract)
        return contract
    return {"schema_version": "momentum/3.0", **rotation,
            "forward_options_summaries": _momentum_forward_batch(rotation, query, params)}


def _momentum_forward_row(symbol: str, source: str, params: dict) -> dict:
    query = {"symbol": symbol, "source": source}
    options = _options_section(query, params, "forward_options")
    forward = options.get("forward_options") or {}
    diagnostics = forward.get("diagnostics") or {}
    return {
        "symbol": symbol,
        "price_regime": (forward.get("price_options_matrix") or {}).get("price_regime"),
        "forward_options_regime": forward.get("regime", "UNAVAILABLE"),
        "leadership_regime": (forward.get("price_options_matrix") or {}).get("state", "UNAVAILABLE"),
        "coverage": diagnostics.get("coverage"),
        "status": forward.get("status", "UNAVAILABLE"),
        "provider": diagnostics.get("provider"),
        "data_mode": forward.get("data_mode"),
        "forward_options": forward,
    }


def _momentum_forward_batch(rotation: dict, query: dict, params: dict) -> dict:
    securities = rotation.get("securities") or {}
    symbols = sorted(str(symbol).upper() for symbol in securities)
    source = query.get("source", "cboe")
    as_of = rotation.get("as_of")
    key = ("momentum-forward-batch", as_of, tuple(symbols), source)
    now = time.time()
    with _cache_lock:
        cached = _cache.get(key)
        if cached and cached[0] > now:
            return deepcopy(cached[1])
    output = {}
    maximum_workers = min(4, max(len(symbols), 1))
    with ThreadPoolExecutor(max_workers=maximum_workers,
                            thread_name_prefix="momentum-forward") as executor:
        futures = {executor.submit(_momentum_forward_row, symbol, source, params): symbol
                   for symbol in symbols}
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                output[symbol] = future.result()
            except Exception as exc:
                output[symbol] = {
                    "symbol": symbol, "price_regime": securities[symbol].get("lifecycle"),
                    "forward_options_regime": "UNAVAILABLE",
                    "leadership_regime": "UNAVAILABLE", "coverage": 0.0,
                    "status": "PROVIDER_REQUIRED", "provider": source,
                    "data_mode": "UNAVAILABLE", "reason": str(exc),
                    "forward_options": {"status": "UNAVAILABLE", "regime": "UNAVAILABLE"},
                }
    payload = {"schema_version": "momentum-forward-options/1.0", "as_of": as_of,
               "source": source, "cache_ttl_seconds": 300,
               "bounded_concurrency": maximum_workers, "symbols": output}
    with _cache_lock:
        _cache[key] = (now + 300, deepcopy(payload))
    return payload


def handle_momentum_v1(query, params): return _momentum_payload(query, params)
def handle_momentum_forward(query, params):
    if query.get("symbol"):
        return _options_section(query, params, "forward_options")
    mechanical = handle_mechanical_flow({"symbol": "SPX"}, params)
    return _momentum_forward_batch(mechanical.get("momentum_rotation") or {}, query, params)
def handle_momentum_leadership(query, params):
    payload = _momentum_payload({}, params)
    return {"schema_version": payload.get("schema_version"), "as_of": payload.get("as_of"),
            "leadership": payload.get("rotation_summary"), "semiconductors": payload.get("semiconductor_rotation", [])}
def handle_momentum_sectors(query, params):
    payload = _momentum_payload({}, params)
    return {"schema_version": payload.get("schema_version"), "as_of": payload.get("as_of"),
            "sectors": payload.get("sector_rotation", [])}
def handle_momentum_events(query, params):
    payload = _momentum_payload({}, params)
    events = [{"symbol": symbol, "event": row.get("agent_event"), "lifecycle": row.get("lifecycle")}
              for symbol, row in payload.get("securities", {}).items() if row.get("agent_event")]
    return {"schema_version": payload.get("schema_version"), "as_of": payload.get("as_of"), "events": events}


def handle_market_structure_evidence(query, params):
    options = handle_options_v1(query, params)["options_intelligence"]
    from cross_strategy import build_cross_strategy_evidence
    try:
        momentum = _momentum_payload({"symbol": query["symbol"], "source": query.get("source", "cboe")}, params)
    except Exception as exc:
        momentum = {"price_momentum": {}, "warning": str(exc)}
    evidence = build_cross_strategy_evidence(
        momentum=momentum.get("price_momentum"),
        forward_options=options.get("forward_options"),
        incremental_flow=options.get("premium_flow"),
        dealer=options.get("positioning", {}).get("oi_gex"),
        breadth=momentum.get("leadership"),
    )
    return {"schema_version": "market-structure-evidence/1.0", "symbol": query["symbol"].upper(),
            "evidence": evidence}


def handle_dte_scenarios(query: dict, params: dict) -> dict:
    from dte_scenarios import time_decay_scenarios
    import math
    try:
        hours = [float(value) for value in query.get("hours", "1,6,24").split(",")]
    except (TypeError, ValueError) as exc:
        raise ValueError("hours must be comma-separated numbers") from exc
    if not 1 <= len(hours) <= 6 or any(not math.isfinite(h) or h <= 0 or h > 168 for h in hours):
        raise ValueError("hours must contain 1–6 finite values in (0, 168]")
    report = handle_intelligence(query, params)
    snapshot = report.get("options_intelligence", {}).get("shared_snapshot", {})
    if not snapshot.get("contracts"):
        return {"status": "UNAVAILABLE", "reason": "No eligible raw contracts for repricing", "scenarios": []}
    normalized = {"symbol": report["symbol"], "market": report["market"],
                  "underlying_price": report["underlying_price"], "timestamp": report["timestamp"],
                  "market_params_used": snapshot.get("market_params_used", {}),
                  "options": snapshot["contracts"], "dte_scope": report.get("dte_scope")}
    return time_decay_scenarios(normalized, hours, query.get("dealer_model") or report.get("exposure", {}).get("dealer_position_model"))


def handle_levels(query: dict, params: dict) -> dict:
    from dte import query_dte_scope
    scope = query_dte_scope(query)
    kwargs = {"dte_scope": scope} if scope is not None else {}
    result = get_intelligence(
        query["symbol"], _source_for_query(query), params, query.get("dealer_model"), **kwargs)
    return {
        "instrument_id": result.get("instrument_id"),
        "underlying_price": result.get("underlying_price"),
        "timestamp": result.get("timestamp"),
        "dte_scope": result.get("dte_scope"),
        "levels": result.get("levels", []),
    }


def handle_fingerprint(query: dict, params: dict) -> dict:
    from fingerprint import build_fingerprint, historical_context
    result = get_intelligence(
        query["symbol"], _source_for_query(query), params, query.get("dealer_model"))
    return {
        "fingerprint": build_fingerprint(result),
        "historical_context": historical_context(query["symbol"].upper(), SNAPSHOTS_DIR),
    }


def handle_similar(query: dict, params: dict) -> dict:
    from fingerprint import find_similar
    return find_similar(query["symbol"].upper(), SNAPSHOTS_DIR,
                        top_n=int(query.get("top", 5)))


def handle_diff(query: dict, params: dict) -> dict:
    from timeseries import analyze_series
    return analyze_series(query["symbol"].upper(), SNAPSHOTS_DIR)


def handle_export(query: dict, params: dict) -> dict:
    from exporters import export_html, export_json, export_levels_csv
    from dte import query_dte_scope
    scope = query_dte_scope(query)
    kwargs = {"dte_scope": scope} if scope is not None else {}
    report = get_intelligence(
        query["symbol"], _source_for_query(query), params, query.get("dealer_model"), **kwargs)
    export_format = query.get("format", "json").lower()
    exporters = {
        "json": ("application/json; charset=utf-8", export_json, "json"),
        "csv": ("text/csv; charset=utf-8", export_levels_csv, "csv"),
        "html": ("text/html; charset=utf-8", export_html, "html"),
    }
    if export_format not in exporters:
        raise ValueError("format 必須是 json、csv 或 html")
    content_type, exporter, extension = exporters[export_format]
    return {
        "_raw_response": exporter(report).encode("utf-8"),
        "content_type": content_type,
        "filename": f"{report['symbol']}-options-report.{extension}",
    }


def handle_calibration(query: dict, params: dict) -> dict:
    from calibration import calibrate_file
    symbol = query["symbol"].upper()
    if not re.fullmatch(r"[A-Z0-9_.-]+", symbol):
        raise ValueError("symbol 含不允許的字元")
    return calibrate_file(CALIBRATION_DIR / f"{symbol}.jsonl")


def handle_forecast(query: dict, params: dict) -> dict:
    from calibration import observation_from_report
    from dte import query_dte_scope
    requested_scope = query_dte_scope(query)
    # Forecast calibration retains its nearest-active-expiry semantics and is
    # deliberately independent of a structural DTE selection.
    report = get_intelligence(
        query["symbol"], _source_for_query(query), params, query.get("dealer_model"))
    observation = observation_from_report(report)
    observation["forecast_scope"] = {
        "mode": "full_active_chain",
        "requested_structural_scope": requested_scope,
        "label": "Forecast uses full active chain and nearest active expiry semantics.",
    }
    body = json.dumps(observation, ensure_ascii=False, indent=2).encode("utf-8")
    return {
        "_raw_response": body,
        "content_type": "application/json; charset=utf-8",
        "filename": f"{report['symbol']}-forecast.json",
    }


def handle_market_history(query: dict, params: dict) -> dict:
    """Return OHLC history without allowing it to replace the analysis price."""
    from market_history import (
        fetch_deribit_history,
        fetch_okx_history,
        fetch_yahoo_history,
        synthetic_demo_history,
        timeframe_config,
    )
    from source_compatibility import validate_source_symbol

    symbol, source = validate_source_symbol(query["symbol"], _source_for_query(query))
    timeframe = timeframe_config(query.get("timeframe", "1d"))["timeframe"]
    key = ("market-history", symbol, source, timeframe)
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    if source == "demo":
        report = get_intelligence(symbol, source, params, query.get("dealer_model"))
        result = synthetic_demo_history(
            symbol, timeframe, report["underlying_price"], report["timestamp"])
    elif source in ("cboe", "ibkr", "futu"):
        # ibkr is a US_EQUITY source like cboe, and market history is explicitly
        # independent from the option-chain analysis anchor -- reuse the same
        # Yahoo Finance chart fetch, no IBKR-specific historical bar endpoint needed.
        result = fetch_yahoo_history(symbol, timeframe)
    elif source == "okx":
        result = fetch_okx_history(symbol, timeframe)
    elif source == "deribit":
        result = fetch_deribit_history(symbol, timeframe)
    else:
        raise ValueError(
            f"{source} 尚未接入行情 K 線；目前支援 IBKR、Cboe、OKX、Deribit 與 Demo"
        )
    with _cache_lock:
        _cache[key] = (now + min(_cache_ttl(source, params), 300), result)
    return result


def handle_positioning(query: dict, params: dict) -> dict:
    """Return a context layer; never silently convert it into a price forecast."""
    from positioning_service import build_market_positioning
    market = query.get("market")
    if not market:
        raise ValueError("缺少必要參數 market")
    market_cap = query.get("market_cap_usd")
    fetch_public = query.get("fetch", "true").lower() not in ("0", "false", "no")
    return build_market_positioning(
        market,
        query.get("symbol"),
        market_cap_usd=float(market_cap) if market_cap is not None else None,
        fetch_public=fetch_public,
    )


def handle_leverage_series(query: dict, params: dict) -> dict:
    """Return market-scoped leverage history without sharing thresholds."""
    market = query.get("market", "KR_EQUITY").upper()
    if market not in ("KR_EQUITY", "US_EQUITY"):
        return {
            "schema_version": "leverage-dashboard/1.0",
            "status": "not_applicable",
            "market": market,
            "reason": "此市場尚未建立可重現的槓桿歷史圖表資料。",
        }
    symbol = query.get("symbol", "SPX").upper()
    key = ("leverage-series", market, symbol if market == "US_EQUITY" else None)
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    if market == "KR_EQUITY":
        from data_sources.kimpremium import fetch_dashboard_payload
        result = fetch_dashboard_payload()
        ttl = 600
    else:
        from data_sources.us_leverage import fetch_dashboard_payload
        result = fetch_dashboard_payload(symbol)
        ttl = 3600
    with _cache_lock:
        _cache[key] = (now + ttl, result)
    return result


def handle_mechanical_flow(query: dict, params: dict) -> dict:
    """Return public mechanical-flow proxies; unavailable inputs stay unavailable."""
    symbol = query.get("symbol", "SPX").upper()
    if symbol not in {"SPX", "SPY", "ES"}:
        return {
            "schema_version": "mechanical-flow/1.0", "status": "not_applicable",
            "symbol": symbol,
            "reason": "機械性資金流模型目前以 SPX / 美國股票市場為範圍。",
        }
    key = ("mechanical-flow", "SPX")
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    from mechanical_flow_monitor import (build_mechanical_flow_snapshot,
                                         persist_successful_snapshot,
                                         read_last_successful_snapshot)
    last_success = read_last_successful_snapshot()

    def refresh_snapshot():
        try:
            try:
                current_leverage = handle_leverage_series(
                    {"market": "US_EQUITY", "symbol": "SPX"}, params)
            except Exception as exc:
                current_leverage = {"status": "UNAVAILABLE", "warnings": [str(exc)]}
            fresh = build_mechanical_flow_snapshot(
                leverage=current_leverage, previous_snapshot=last_success)
            fresh["symbol"] = "SPX"
            persist_successful_snapshot(fresh)
            with _cache_lock:
                _cache[key] = (time.time() + 1800, fresh)
        except Exception:
            # The foreground keeps the last real snapshot. Provider errors are
            # exposed on a synchronous refresh or the next successful payload.
            return

    if last_success and query.get("refresh", "background").lower() not in {"1", "true", "sync"}:
        result = deepcopy(last_success)
        result.update({"symbol": "SPX", "served_from_last_success": True,
                       "background_refresh_started_at": datetime.now(timezone.utc).isoformat()})
        threading.Thread(target=refresh_snapshot, daemon=True,
                         name="mechanical-flow-refresh").start()
        with _cache_lock:
            _cache[key] = (now + 300, result)
        return result
    try:
        leverage = handle_leverage_series({"market": "US_EQUITY", "symbol": "SPX"}, params)
    except Exception as exc:
        leverage = {"status": "UNAVAILABLE", "warnings": [str(exc)]}
    try:
        result = build_mechanical_flow_snapshot(
            leverage=leverage, previous_snapshot=last_success)
        persist_successful_snapshot(result)
    except Exception as exc:
        fallback = read_last_successful_snapshot()
        if fallback:
            result = deepcopy(fallback)
            result.update({"status": "DEGRADED_STALE_FALLBACK",
                           "live_refresh_failed_at": datetime.now(timezone.utc).isoformat(),
                           "live_refresh_error": str(exc),
                           "stale_fallback": True})
            result["warnings"] = list(result.get("warnings") or []) + [
                "Live refresh failed; the last successful real snapshot is shown and explicitly marked stale."]
        else:
            result = {"schema_version": "mechanical-flow/1.0", "status": "UNAVAILABLE",
                      "reason": str(exc), "warnings": ["Upstream public proxy is unavailable; no neutral value was substituted."]}
    result["symbol"] = "SPX"
    with _cache_lock:
        _cache[key] = (now + 1800, result)
    return result


def handle_macro_liquidity(query: dict, params: dict) -> dict:
    """Return the independent Macro Liquidity & Funding Stress layer."""
    from macro.composite import build_macro_snapshot, cross_regime
    from macro.history import ScoreHistoryStore, daily_history
    fetch_public = query.get("fetch", "true").lower() not in ("0", "false", "no")
    key = ("macro-liquidity", fetch_public)
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            result = deepcopy(hit[1])
        else:
            store = ScoreHistoryStore()
            histories = store.load()
            macro_history = daily_history(histories["macro_score_history"])
            yen_history = daily_history(histories["yen_carry_score_history"])
            result = build_macro_snapshot(
                fetch_public=fetch_public,
                macro_history=macro_history,
                yen_history=yen_history,
            )
            captured = store.capture_live(result) if fetch_public else False
            if captured:
                histories = store.load()
                macro_history = daily_history(histories["macro_score_history"])
                yen_history = daily_history(histories["yen_carry_score_history"])
            result["score_history"] = {
                "storage": "persistent_live_daily_capture",
                "macro_observations": len(macro_history),
                "yen_carry_observations": len(yen_history),
                "captured": captured,
                "retroactive_rebuild": False,
            }
            _cache[key] = (now + 1800, result)
    mechanical_score = query.get("mechanical_score")
    result["cross_regime"] = cross_regime(
        float(mechanical_score) if mechanical_score is not None else None, result.get("score"))
    return result


def _versioned_leverage_dataset(query: dict) -> dict:
    from leverage_api import load_leverage_dataset
    as_of = query.get("as_of")
    key = ("leverage-v1", as_of, os.environ.get("LEVERAGED_ETF_CSV"))
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    result = load_leverage_dataset(as_of=as_of)
    with _cache_lock:
        _cache[key] = (now + 300, result)
    return result


def handle_leverage_v1_summary(query: dict, params: dict) -> dict:
    from leverage_api import build_summary
    return build_summary(_versioned_leverage_dataset(query))


def handle_leverage_v1_single_stock(query: dict, params: dict) -> dict:
    from leverage_api import select_single_stock
    return select_single_stock(_versioned_leverage_dataset(query), query.get("underlying"))


def handle_leverage_v1_series(query: dict, params: dict) -> dict:
    from leverage_api import select_series
    underlying = query.get("underlying")
    if not underlying:
        raise ValueError("missing required parameter underlying")
    return select_series(_versioned_leverage_dataset(query), underlying, query.get("since"))


def handle_leverage_v1_health(query: dict, params: dict) -> dict:
    from leverage_api import health
    return health(_versioned_leverage_dataset(query))


def handle_leverage_v1_events(query: dict, params: dict) -> dict:
    from leverage_api import select_events
    return select_events(_versioned_leverage_dataset(query), query.get("underlying"))


def handle_leverage_v1_state(query: dict, params: dict) -> dict:
    from leverage_api import select_state
    if not query.get("underlying"):
        raise ValueError("missing required parameter underlying")
    return select_state(_versioned_leverage_dataset(query), query["underlying"])


def handle_leverage_v1_normalization(query: dict, params: dict) -> dict:
    from leverage_api import select_normalization
    if not query.get("underlying"):
        raise ValueError("missing required parameter underlying")
    return select_normalization(_versioned_leverage_dataset(query), query["underlying"])


def handle_leverage_agent_json(query: dict, params: dict) -> dict:
    from leverage_api import agent_manifest
    return agent_manifest()


def handle_leverage_agent_md(query: dict, params: dict) -> dict:
    from leverage_api import agent_markdown
    return {"_raw_response": agent_markdown().encode("utf-8"),
            "content_type": "text/markdown; charset=utf-8"}


def handle_leverage_openapi(query: dict, params: dict) -> dict:
    from leverage_api import openapi_document
    return openapi_document()


def _market_structure_payload(query: dict) -> dict:
    from market_structure_service import build_market_structure
    market = query.get("market", "US_EQUITY").upper()
    symbol = query.get("symbol") or ("SPX" if market == "US_EQUITY" else "KOSPI")
    fetch_public = query.get("fetch", "true").lower() not in ("0", "false", "no")
    key = ("market-structure", market, symbol.upper(), fetch_public)
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    result = build_market_structure(market, symbol, fetch_public=fetch_public)
    with _cache_lock:
        _cache[key] = (now + (600 if market == "KR_EQUITY" else 1800), result)
    return result


def handle_market_structure_summary(query: dict, params: dict) -> dict:
    return _market_structure_payload(query)


def handle_market_structure_channels(query: dict, params: dict) -> dict:
    payload = _market_structure_payload(query)
    return {
        "data": payload["data"]["channels"], "status": payload["status"],
        "metadata": payload["metadata"], "source": payload["source"],
        "as_of": payload["as_of"], "warnings": payload["warnings"],
        "limitations": payload["limitations"], "errors": payload["errors"],
    }


def handle_market_structure_channel(query: dict, params: dict) -> dict:
    from market_structure_service import select_channel
    channel_id = query.get("channel_id")
    if not channel_id:
        raise ValueError("missing channel_id")
    return select_channel(_market_structure_payload(query), channel_id)


def handle_market_structure_narrative(query: dict, params: dict) -> dict:
    payload = _market_structure_payload(query)
    return {
        "data": payload["narrative"], "status": payload["status"],
        "metadata": payload["metadata"], "source": payload["source"],
        "as_of": payload["as_of"], "warnings": payload["warnings"],
        "limitations": payload["limitations"], "errors": payload["errors"],
    }


def handle_market_structure_health(query: dict, params: dict) -> dict:
    payload = _market_structure_payload(query)
    return {
        "data": payload["metadata"], "status": payload["status"],
        "metadata": {"market": payload["market"], "symbol": payload["symbol"]},
        "source": payload["source"], "as_of": payload["as_of"],
        "warnings": payload["warnings"], "limitations": payload["limitations"],
        "errors": payload["errors"],
    }


def _channel_group(query: dict, ids: set[str], market: str) -> dict:
    scoped = dict(query)
    scoped["market"] = market
    payload = _market_structure_payload(scoped)
    channels = [item for item in payload["data"]["channels"] if item["channel_id"] in ids]
    return {
        "data": channels, "status": payload["status"], "metadata": payload["metadata"],
        "source": list(dict.fromkeys(item["source_name"] for item in channels
                                     if item["status"] in {"live", "delayed", "proxy", "stale"})),
        "as_of": payload["as_of"], "warnings": payload["warnings"],
        "limitations": [limit for item in channels for limit in item["limitations"]],
        "errors": payload["errors"],
    }


def handle_ms_us_leverage(query, params):
    return _channel_group(query, {"us_margin", "us_cftc_equity_futures", "us_leveraged_etfs", "us_occ_retail_options", "us_cta", "us_risk_parity", "us_balanced_funds", "us_fund_flows", "us_short_interest", "us_long_term_ledger"}, "US_EQUITY")


def handle_ms_us_cftc(query, params): return _channel_group(query, {"us_cftc_equity_futures"}, "US_EQUITY")
def handle_ms_us_margin(query, params): return _channel_group(query, {"us_margin"}, "US_EQUITY")
def handle_ms_us_etfs(query, params): return _channel_group(query, {"us_leveraged_etfs"}, "US_EQUITY")
def handle_ms_us_cta(query, params): return _channel_group(query, {"us_cta"}, "US_EQUITY")
def handle_ms_us_risk_parity(query, params): return _channel_group(query, {"us_risk_parity"}, "US_EQUITY")
def handle_ms_us_balanced(query, params): return _channel_group(query, {"us_balanced_funds"}, "US_EQUITY")
def handle_ms_us_flows(query, params): return _channel_group(query, {"us_fund_flows", "us_long_term_ledger"}, "US_EQUITY")
def handle_ms_kr_leverage(query, params): return _channel_group(query, {"kr_margin", "kr_capacity"}, "KR_EQUITY")
def handle_ms_kr_etfs(query, params): return _channel_group(query, {"kr_leveraged_etfs"}, "KR_EQUITY")
def handle_ms_kr_stress(query, params): return _channel_group(query, {"kr_stress_events"}, "KR_EQUITY")
def handle_ms_kr_foreign(query, params): return _channel_group(query, {"kr_foreign_flows"}, "KR_EQUITY")
def handle_ms_kr_cross_checks(query, params): return _channel_group(query, {"kr_single_stock_futures", "kr_vkospi_vix", "kr_hf_public_proxy", "kr_breadth", "kr_fundamentals"}, "KR_EQUITY")


ROUTES = {
    "/api/options/intelligence": (handle_intelligence, True),
    "/api/v1/options": (handle_options_v1, True),
    "/api/v1/options/skew": (handle_options_v1_skew, True),
    "/api/v1/options/flow": (handle_options_v1_flow, True),
    "/api/v1/options/positioning": (handle_options_v1_positioning, True),
    "/api/v1/options/earnings": (handle_options_v1_earnings, True),
    "/api/v1/momentum": (handle_momentum_v1, False),
    "/api/v1/momentum/forward-options": (handle_momentum_forward, False),
    "/api/v1/momentum/leadership": (handle_momentum_leadership, False),
    "/api/v1/momentum/sectors": (handle_momentum_sectors, False),
    "/api/v1/momentum/events": (handle_momentum_events, False),
    "/api/v1/market-structure/evidence": (handle_market_structure_evidence, True),
    "/api/options/dte-scenarios": (handle_dte_scenarios, True),
    "/api/options/levels": (handle_levels, True),
    "/api/options/fingerprint": (handle_fingerprint, True),
    "/api/options/similar": (handle_similar, True),   # 只讀快照,不打外部 API
    "/api/options/diff": (handle_diff, True),
    "/api/options/export": (handle_export, True),
    "/api/options/calibration": (handle_calibration, True),
    "/api/options/forecast": (handle_forecast, True),
    "/api/options/market-history": (handle_market_history, True),
    "/api/options/positioning": (handle_positioning, False),
    "/api/options/leverage-series": (handle_leverage_series, False),
    "/api/options/mechanical-flow": (handle_mechanical_flow, False),
    "/api/options/macro-liquidity": (handle_macro_liquidity, False),
    "/api/v1/leverage/summary": (handle_leverage_v1_summary, False),
    "/api/v1/leverage/single-stock-etf": (handle_leverage_v1_single_stock, False),
    "/api/v1/leverage/single-stock-etf/series": (handle_leverage_v1_series, False),
    "/api/v1/leverage/health": (handle_leverage_v1_health, False),
    "/api/v1/leverage/events": (handle_leverage_v1_events, False),
    "/api/v1/leverage/state": (handle_leverage_v1_state, False),
    "/api/v1/leverage/normalization": (handle_leverage_v1_normalization, False),
    "/api/v1/leverage/agent.json": (handle_leverage_agent_json, False),
    "/api/v1/leverage/agent.md": (handle_leverage_agent_md, False),
    "/api/v1/leverage/openapi.json": (handle_leverage_openapi, False),
    "/api/market-structure/summary": (handle_market_structure_summary, False),
    "/api/market-structure/channels": (handle_market_structure_channels, False),
    "/api/market-structure/narrative": (handle_market_structure_narrative, False),
    "/api/market-structure/data-health": (handle_market_structure_health, False),
    "/api/market-structure/us/leverage": (handle_ms_us_leverage, False),
    "/api/market-structure/us/cftc": (handle_ms_us_cftc, False),
    "/api/market-structure/us/margin": (handle_ms_us_margin, False),
    "/api/market-structure/us/leveraged-etfs": (handle_ms_us_etfs, False),
    "/api/market-structure/us/cta": (handle_ms_us_cta, False),
    "/api/market-structure/us/risk-parity": (handle_ms_us_risk_parity, False),
    "/api/market-structure/us/balanced-funds": (handle_ms_us_balanced, False),
    "/api/market-structure/us/flows": (handle_ms_us_flows, False),
    "/api/market-structure/kr/leverage": (handle_ms_kr_leverage, False),
    "/api/market-structure/kr/leveraged-etfs": (handle_ms_kr_etfs, False),
    "/api/market-structure/kr/stress-events": (handle_ms_kr_stress, False),
    "/api/market-structure/kr/foreign-flows": (handle_ms_kr_foreign, False),
    "/api/market-structure/kr/cross-checks": (handle_ms_kr_cross_checks, False),
}


class Handler(BaseHTTPRequestHandler):
    server_params = None  # 由 main() 注入

    def _send_json(self, status: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")  # 供 Wave 前端直接 fetch
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # Browser navigation cancelled an in-flight response.

    def _send_bytes(self, status: int, body: bytes, content_type: str, filename: str | None = None):
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # Browser navigation cancelled an in-flight response.

    def do_GET(self):  # noqa: N802 (http.server 的介面命名)
        parsed = urllib.parse.urlparse(self.path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        if parsed.path == "/health":
            self._send_json(200, {"status": "ok", "cached_keys": len(_cache)})
            return

        page_paths = {
            "/": MONITOR_APP_PATH,
            "/leverage": MONITOR_APP_PATH,
            "/monitor": MONITOR_APP_PATH,
        }
        if parsed.path in page_paths:
            page_path = page_paths[parsed.path]
            if not page_path.exists():
                self._send_json(404, {"error": "dashboard 尚未安裝"})
                return
            self._send_bytes(200, page_path.read_bytes(), "text/html; charset=utf-8")
            return

        if parsed.path in VIZ_ASSETS:
            asset_path = VIZ_ASSETS[parsed.path]
            if not asset_path.exists():
                self._send_json(404, {"error": "dashboard asset 尚未安裝"})
                return
            content_type = "text/css; charset=utf-8" if asset_path.suffix == ".css" else "application/javascript; charset=utf-8"
            self._send_bytes(200, asset_path.read_bytes(), content_type)
            return

        route = ROUTES.get(parsed.path)
        if route is None and parsed.path.startswith("/api/market-structure/channel/"):
            query["channel_id"] = parsed.path.rsplit("/", 1)[-1]
            route = (handle_market_structure_channel, False)
        if route is None:
            self._send_json(404, {"error": f"未知路徑: {parsed.path}",
                                  "available": ["/health"] + sorted(ROUTES)})
            return

        handler_fn, needs_symbol = route
        if needs_symbol and not query.get("symbol"):
            self._send_json(400, {"error": "缺少必要參數 symbol"})
            return

        try:
            payload = handler_fn(query, self.server_params)
            if payload.get("_raw_response") is not None:
                self._send_bytes(
                    200, payload["_raw_response"], payload["content_type"], payload.get("filename"))
            else:
                self._send_json(200, payload)
        except ValueError as exc:      # 參數/資料源層面的已知錯誤
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:       # 上游 API 掛掉等
            self._send_json(502, {"error": f"上游或內部錯誤: {exc}"})

    def log_message(self, fmt, *args):
        print(f"[server] {self.address_string()} {fmt % args}", file=sys.stderr)


def main():
    params = load_server_params()
    port = params.get("port", 8788)
    host = params.get("host", "127.0.0.1")
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    if "--host" in sys.argv:
        host = sys.argv[sys.argv.index("--host") + 1]

    Handler.server_params = params
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Monitor API 服務中: http://{host}:{port} "
          f"(端點見 /health 的 404 提示或 server.py docstring)", file=sys.stderr)
    server.serve_forever()


if __name__ == "__main__":
    main()
