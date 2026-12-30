"""Disk cache and archived intraday model snapshots."""

import hashlib
import json
import re
import time
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from market_calendar import last_completed_us_session
from snapshot_io import write_snapshot

from .runtime import DISK_CACHE_DIR, INTRADAY_ARCHIVE_DIR


def scope_cache_identity(scope: str | dict | None) -> str:
    """Stable filesystem/hash identity for an options DTE scope."""
    if scope is None or scope == "":
        return "all"
    canonical = (
        json.dumps(scope, sort_keys=True, separators=(",", ":"), default=str)
        if isinstance(scope, dict)
        else str(scope)
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def attach_current_session(result: dict, observed_at: datetime | None = None) -> dict:
    """Refresh request-time exchange state without rewriting snapshot state."""
    from market_calendar import session_status

    current_session_at = observed_at or datetime.now(timezone.utc)
    result["current_session"] = {
        **session_status(current_session_at, result.get("market", "US_EQUITY")),
        "observed_at": current_session_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    return result


def _disk_cache_path(
    symbol: str,
    source: str,
    dealer_model: str | None,
    trade_provider: str | None,
    cache_dir: Path = DISK_CACHE_DIR,
    dte_scope: str | dict | None = None,
) -> Path:
    scope_identity = scope_cache_identity(dte_scope)
    identity = "__".join(
        (
            source,
            symbol.upper(),
            dealer_model or "default",
            trade_provider or "no-trade-provider",
            scope_identity,
        )
    )
    safe_identity = re.sub(r"[^A-Za-z0-9_.-]+", "_", identity)
    return cache_dir / f"{safe_identity}.json"


def load_disk_cache(
    symbol: str,
    source: str,
    dealer_model: str | None,
    trade_provider: str | None,
    ttl: int,
    cache_dir: Path = DISK_CACHE_DIR,
    dte_scope: str | dict | None = None,
) -> dict | None:
    """Reuse a recent complete result after a server restart."""
    path = _disk_cache_path(symbol, source, dealer_model, trade_provider, cache_dir, dte_scope)
    try:
        age = time.time() - path.stat().st_mtime
        if age < 0 or age >= ttl:
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return None
        if source in {"cboe", "marketdata"}:
            if payload.get("symbol") != symbol or (payload.get("provenance") or {}).get("source") != source:
                return None
            stamp = datetime.fromisoformat(str(payload.get("timestamp")).replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)
            if (
                stamp.tzinfo is None
                or stamp > now
                or stamp.astimezone(ZoneInfo("America/New_York")).date() < last_completed_us_session(now)
            ):
                return None
        return payload
    except (OSError, ValueError, TypeError):
        return None


def save_disk_cache(
    result: dict,
    symbol: str,
    source: str,
    dealer_model: str | None,
    trade_provider: str | None,
    cache_dir: Path = DISK_CACHE_DIR,
    dte_scope: str | dict | None = None,
) -> None:
    """Persist the API result atomically so cold starts can avoid a provider round-trip."""
    path = _disk_cache_path(symbol, source, dealer_model, trade_provider, cache_dir, dte_scope)
    try:
        write_snapshot(path, result)
    except (OSError, TypeError, ValueError):
        # Disk caching is an optimization; a read-only or full disk must not fail analysis.
        return


def _intraday_archive_path(
    symbol: str,
    source: str,
    dealer_model: str | None,
    archive_dir: Path = INTRADAY_ARCHIVE_DIR,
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
    path = _intraday_archive_path(str(result.get("symbol", "")), source, dealer_model, archive_dir)
    write_snapshot(path, payload)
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
    path = _intraday_archive_path(str(result.get("symbol", "")), source, dealer_model, archive_dir)
    if not path.exists():
        outlook["historical_model"] = {
            "status": "not_saved",
            "message": ("尚未保存此標的的開盤期間有效模型；下一次開盤時計算成功後會自動保留。"),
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
        "warning": ("這是最近一次開盤期間保存的模型，不是目前休市狀態或下一交易日的即時預測。"),
    }
    return result
