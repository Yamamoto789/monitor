"""Live macro capture and cross-regime queries."""

import math

from .runtime import monitor_cache


def load_snapshot(fetch_public: bool) -> dict:
    from macro.composite import build_macro_snapshot
    from macro.history import ScoreHistoryStore, daily_history

    store = ScoreHistoryStore()
    history_error = None
    try:
        histories = store.load()
    except (ValueError, OSError) as exc:
        history_error = str(exc)
        histories = {"macro_score_history": [], "yen_carry_score_history": []}
    macro_history = daily_history(histories["macro_score_history"])
    yen_history = daily_history(histories["yen_carry_score_history"])
    result = build_macro_snapshot(
        fetch_public=fetch_public,
        macro_history=macro_history,
        yen_history=yen_history,
    )
    captured = False
    if fetch_public and history_error is None:
        try:
            captured = store.capture_live(result)
        except (ValueError, OSError) as exc:
            history_error = str(exc)
    if history_error:
        result.setdefault("warnings", []).append("History preserved: " + history_error)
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
    return result


def handle_macro_liquidity(query: dict, params: dict) -> dict:
    """Return the independent Macro Liquidity & Funding Stress layer."""
    from macro.composite import cross_regime

    fetch_public = query.get("fetch", "true").lower() not in ("0", "false", "no")
    key = ("macro-liquidity", fetch_public)

    score = query.get("mechanical_score")
    score = float(score) if score is not None else None
    if score is not None and not (math.isfinite(score) and 0 <= score <= 100):
        raise ValueError("mechanical_score must be finite and between 0 and 100")
    result = dict(monitor_cache.get(key, 1800, lambda: load_snapshot(fetch_public)))
    result["cross_regime"] = cross_regime(score, result.get("score"), result["cross_regime_thresholds"])
    return result
