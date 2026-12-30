"""Trade-level premium and Greek flow with explicit side conventions."""

from __future__ import annotations

from typing import Any
from datetime import datetime, timezone

from classify import classify_trades
from trade_time import canonical_trade_time_ms


def _epoch_ms(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value if value > 10_000_000_000 else value * 1000)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("trade timestamp must be timezone-aware")
    return int(parsed.astimezone(timezone.utc).timestamp() * 1000)


def _empty_bucket() -> dict:
    return {
        "ncp_usd": 0.0,
        "npp_usd": 0.0,
        "call_ask_premium_usd": 0.0,
        "call_bid_premium_usd": 0.0,
        "put_ask_premium_usd": 0.0,
        "put_bid_premium_usd": 0.0,
        "gross_taker_net_premium_usd": 0.0,
        "directional_net_premium_usd": 0.0,
        "net_premium_usd": 0.0,
        "signed_delta_shares": 0.0,
        "signed_delta_notional_usd": 0.0,
        "signed_gamma": 0.0,
        "signed_vega": 0.0,
        "classified_trades": 0,
        "unknown_trades": 0,
        "total_trades": 0,
        "classified_premium_usd": 0.0,
        "unknown_premium_usd": 0.0,
        "total_gross_premium_usd": 0.0,
        "delta_eligible_trades": 0,
        "delta_notional_eligible_trades": 0,
        "delta_missing_spot_trades": 0,
        "delta_missing_trades": 0,
        "vega_eligible_trades": 0,
        "vega_missing_or_unknown_unit_trades": 0,
        "gamma_eligible_trades": 0,
        "gamma_missing_trades": 0,
        "premium_eligible_trades": 0,
        "missing_multiplier_trades": 0,
    }


def _accumulate(bucket: dict, trade: dict, *, quote_only: bool = False) -> None:
    bucket["total_trades"] += 1
    method = trade.get("classification_method")
    side = trade.get("side")
    amount = float(trade.get("amount", trade.get("size", 0)) or 0)
    price = float(trade.get("price", 0) or 0)
    if quote_only and method not in {"AT_ASK", "AT_BID"}:
        side = None
    multiplier = trade.get("multiplier")
    if multiplier is None:
        bucket["missing_multiplier_trades"] += 1
        gross_premium = None
    else:
        multiplier = float(multiplier)
        bucket["premium_eligible_trades"] += 1
        gross_premium = price * amount * multiplier
        bucket["total_gross_premium_usd"] += gross_premium
    if quote_only and trade.get("quote_quality") == "SEVERELY_STALE":
        bucket["unknown_trades"] += 1
        bucket["unknown_premium_usd"] += gross_premium or 0
        bucket["stale_quote_trade_count"] = bucket.get("stale_quote_trade_count", 0) + 1
        bucket["stale_quote_premium_usd"] = bucket.get("stale_quote_premium_usd", 0.0) + (gross_premium or 0)
        return
    if side not in {"buy", "sell"}:
        bucket["unknown_trades"] += 1
        bucket["unknown_premium_usd"] += gross_premium or 0
        return
    bucket["classified_trades"] += 1
    bucket["classified_premium_usd"] += gross_premium or 0
    sign = 1 if side == "buy" else -1
    premium = sign * gross_premium if gross_premium is not None else None
    if premium is not None and trade.get("type") == "call":
        bucket["ncp_usd"] += premium
        bucket["call_ask_premium_usd" if side == "buy" else "call_bid_premium_usd"] += gross_premium
    elif premium is not None and trade.get("type") == "put":
        bucket["npp_usd"] += premium
        bucket["put_ask_premium_usd" if side == "buy" else "put_bid_premium_usd"] += gross_premium
    delta = trade.get("delta")
    gamma = trade.get("gamma")
    vega = trade.get("vega")
    if isinstance(delta, (int, float)):
        bucket["delta_eligible_trades"] += 1
        if multiplier is not None:
            delta_shares = sign * float(delta) * amount * multiplier
            bucket["signed_delta_shares"] += delta_shares
        else:
            delta_shares = None
        if delta_shares is not None and isinstance(trade.get("index_price"), (int, float)):
            bucket["delta_notional_eligible_trades"] += 1
            bucket["signed_delta_notional_usd"] += delta_shares * trade["index_price"]
        elif delta_shares is not None:
            bucket["delta_missing_spot_trades"] += 1
    else:
        bucket["delta_missing_trades"] += 1
    if isinstance(gamma, (int, float)) and multiplier is not None:
        bucket["gamma_eligible_trades"] += 1
        bucket["signed_gamma"] += sign * float(gamma) * amount * multiplier
    else:
        bucket["gamma_missing_trades"] += 1
    if isinstance(vega, (int, float)) and multiplier is not None:
        unit = str(trade.get("vega_unit") or "").upper()
        if unit in {"PER_1_VOL_POINT", "PER_1_IV_UNIT"}:
            normalized_vega = float(vega) if unit == "PER_1_VOL_POINT" else float(vega) / 100
            bucket["signed_vega"] += sign * normalized_vega * amount * multiplier
            bucket["vega_eligible_trades"] += 1
        else:
            bucket["vega_missing_or_unknown_unit_trades"] += 1
    else:
        bucket["vega_missing_or_unknown_unit_trades"] += 1


def _finalize(bucket: dict) -> dict:
    result = dict(bucket)
    result["gross_taker_net_premium_usd"] = result["ncp_usd"] + result["npp_usd"]
    result["directional_net_premium_usd"] = result["ncp_usd"] - result["npp_usd"]
    result["call_net_premium_usd"] = result["ncp_usd"]
    result["put_net_premium_usd"] = result["npp_usd"]
    # Compatibility alias: historically this field meant call net + put net.
    result["net_premium_usd"] = result["gross_taker_net_premium_usd"]
    total = result["total_trades"]
    result["classification_coverage"] = result["classified_trades"] / total if total else None
    result["multiplier_coverage"] = result["premium_eligible_trades"] / total if total else None
    gross = result["total_gross_premium_usd"]
    result["classified_premium_coverage"] = result["classified_premium_usd"] / gross if gross else None
    result["trade_count_total"] = total
    result["quote_side_eligible_count"] = total
    result["classified_side_count"] = result["classified_trades"]
    result["multiplier_eligible_count"] = result["premium_eligible_trades"]
    result["delta_eligible_count"] = result["delta_eligible_trades"]
    result["delta_notional_eligible_count"] = result["delta_notional_eligible_trades"]
    result["gamma_eligible_count"] = result["gamma_eligible_trades"]
    result["vega_eligible_count"] = result["vega_eligible_trades"]
    result["side_classification_coverage"] = result["classification_coverage"]
    result["premium_notional_coverage"] = result["premium_eligible_trades"] / total if total else None
    result["delta_greek_coverage"] = result["delta_eligible_trades"] / total if total else None
    result["delta_notional_coverage"] = result["delta_notional_eligible_trades"] / total if total else None
    result["gamma_notional_coverage"] = result["gamma_eligible_trades"] / total if total else None
    result["vega_notional_coverage"] = result["vega_eligible_trades"] / total if total else None
    result["aggressor_classification_coverage"] = result["side_classification_coverage"]
    result["quote_side_premium_coverage"] = result["classified_premium_coverage"]
    result["directional_delta_notional_coverage"] = result["delta_notional_coverage"]
    result["directional_gamma_notional_coverage"] = result["gamma_eligible_trades"] / total if total else None
    result["directional_vega_notional_coverage"] = result["vega_eligible_trades"] / total if total else None
    result["delta_coverage"] = result["delta_notional_coverage"]
    result["vega_unit_coverage"] = result["directional_vega_notional_coverage"]
    result["gamma_coverage"] = result["directional_gamma_notional_coverage"]
    if not result["delta_notional_eligible_trades"]:
        result["signed_delta_notional_usd"] = None
    for key, value in list(result.items()):
        if isinstance(value, float):
            result[key] = round(value, 4)
    return result


def compute_premium_flow(snapshot: dict) -> dict:
    raw_trades = snapshot.get("trades", [])
    classified = classify_trades(raw_trades) if raw_trades else {
        "all_trades": [], "sweeps": [], "classification_coverage": None,
        "method_counts": {}, "unclassified_count": 0,
    }
    trades = classified["all_trades"]
    as_of_ms = _epoch_ms(snapshot["as_of"])
    windows = {"1m": 60_000, "5m": 300_000, "session": None}
    classifier_side, quote_side = {}, {}
    for name, width in windows.items():
        selected = []
        for trade in trades:
            timestamp = canonical_trade_time_ms(trade)
            if width is None:
                selected.append(trade)
            elif as_of_ms is not None and timestamp is not None and 0 <= as_of_ms - timestamp <= width:
                selected.append(trade)
        classifier_bucket, quote_bucket = _empty_bucket(), _empty_bucket()
        for trade in selected:
            _accumulate(classifier_bucket, trade)
            _accumulate(quote_bucket, trade, quote_only=True)
        classifier_side[name] = _finalize(classifier_bucket)
        quote_side[name] = _finalize(quote_bucket)
        # NCP/NPP are quote-rule measures even when the broader classifier can
        # infer a side from ticks. Keep Greek direction on the broad classifier.
        for field in ("ncp_usd", "npp_usd", "call_ask_premium_usd",
                      "call_bid_premium_usd", "put_ask_premium_usd",
                      "put_bid_premium_usd", "gross_taker_net_premium_usd",
                      "directional_net_premium_usd", "call_net_premium_usd",
                      "put_net_premium_usd", "net_premium_usd"):
            classifier_side[name][field] = quote_side[name][field]

    def intraday_series(interval_ms: int) -> list[dict]:
        grouped: dict[int, list[dict]] = {}
        for trade in trades:
            timestamp = canonical_trade_time_ms(trade)
            if timestamp is not None:
                grouped.setdefault(timestamp // interval_ms * interval_ms, []).append(trade)
        output = []
        cumulative = {"ncp_usd": 0.0, "npp_usd": 0.0,
                      "directional_net_premium_usd": 0.0,
                      "signed_delta_notional_usd": 0.0, "net_volume": 0.0}
        for timestamp, bucket_trades in sorted(grouped.items()):
            classifier_bucket, quote_bucket = _empty_bucket(), _empty_bucket()
            for trade in bucket_trades:
                _accumulate(classifier_bucket, trade)
                _accumulate(quote_bucket, trade, quote_only=True)
            row = _finalize(classifier_bucket)
            quote_row = _finalize(quote_bucket)
            for field in ("ncp_usd", "npp_usd", "gross_taker_net_premium_usd",
                          "directional_net_premium_usd", "unknown_premium_usd"):
                row[field] = quote_row[field]
            row["timestamp"] = datetime.fromtimestamp(
                timestamp / 1000, timezone.utc).isoformat().replace("+00:00", "Z")
            row["underlying_price"] = next((
                float(trade.get("index_price", trade.get("underlying_price")))
                for trade in reversed(bucket_trades)
                if isinstance(trade.get("index_price", trade.get("underlying_price")),
                              (int, float))), None)
            row["net_volume"] = sum(
                (1 if trade.get("side") == "buy" else -1 if trade.get("side") == "sell" else 0)
                * float(trade.get("amount", trade.get("size", 0)) or 0)
                for trade in bucket_trades)
            for field in cumulative:
                value = row.get(field)
                if isinstance(value, (int, float)):
                    cumulative[field] += value
                row[f"cumulative_{field}"] = round(cumulative[field], 4)
            output.append(row)
        return output

    time_series = {"1m": intraday_series(60_000), "5m": intraday_series(300_000)}

    stale = [trade for trade in trades
             if trade.get("quote_quality") in {"MODERATELY_STALE", "SEVERELY_STALE"}]
    severely_stale = [trade for trade in trades if trade.get("quote_quality") == "SEVERELY_STALE"]
    session = classifier_side["session"]
    quote_session = quote_side["session"]
    delta_flow = session.get("signed_delta_notional_usd")
    delta_coverage = session.get("delta_coverage")
    if not trades or not isinstance(delta_coverage, (int, float)) or not delta_coverage or delta_flow is None:
        flow_state = "UNAVAILABLE"
    elif delta_flow > 0:
        flow_state = "POSITIVE_DELTA_FLOW"
    elif delta_flow < 0:
        flow_state = "NEGATIVE_DELTA_FLOW"
    else:
        flow_state = "MIXED_DELTA_FLOW"
    quality = {
        "trade_coverage": classified.get("classification_coverage"),
        "delta_coverage": session.get("delta_coverage"),
        "vega_unit_coverage": session.get("vega_unit_coverage"),
        "quote_freshness": "DEGRADED" if stale else "GOOD" if trades else "UNAVAILABLE",
        "history_status": "NOT_APPLICABLE",
        "multiplier_coverage": session.get("multiplier_coverage"),
    }
    premium_coverage = quote_session.get("premium_notional_coverage")
    quote_classified = quote_session.get("classified_trades", 0)
    quote_coverage = quote_session.get("side_classification_coverage")
    premium_status = ("AVAILABLE" if quote_coverage == 1 and premium_coverage == 1 else
                      "PARTIAL" if quote_classified and isinstance(
                          premium_coverage, (int, float)) and premium_coverage > 0 else
                      "UNAVAILABLE")
    def greek_component(name: str, coverage: float | None) -> dict:
        return {"status": "AVAILABLE" if coverage == 1 else
                          "PARTIAL" if isinstance(coverage, (int, float)) and coverage > 0 else
                          "UNAVAILABLE",
                "coverage": coverage,
                "source_quality": "TRADE_OR_PIT_CHAIN_SNAPSHOT"}
    return {
        "status": premium_status if trades else "UNAVAILABLE",
        "state": flow_state,
        "quality": quality,
        "data_mode": snapshot.get("data_mode"),
        "classifier_side": classifier_side,
        "quote_side": quote_side,
        "time_series": time_series,
        "session_cumulative": time_series["1m"],
        "sweeps": classified.get("sweeps", []),
        "components": {
            "premium_flow": {"status": premium_status, "coverage": premium_coverage},
            "delta_flow": greek_component("delta", session.get("delta_coverage")),
            "gamma_flow": greek_component("gamma", session.get("gamma_coverage")),
            "vega_flow": greek_component("vega", session.get("vega_unit_coverage")),
            "open_close": {"status": "AVAILABLE" if snapshot.get("open_close") else "PROVIDER_REQUIRED"},
        },
        "diagnostics": {
            "side_classification_coverage": session.get("side_classification_coverage"),
            "premium_notional_coverage": session.get("premium_notional_coverage"),
            "delta_greek_coverage": session.get("delta_greek_coverage"),
            "delta_notional_coverage": session.get("delta_notional_coverage"),
            "gamma_notional_coverage": session.get("gamma_notional_coverage"),
            "vega_notional_coverage": session.get("vega_notional_coverage"),
            "method_counts": classified.get("method_counts", {}),
            "unknown_trade_count": classified.get("unclassified_count", 0),
            "stale_quote_share": len(stale) / len(trades) if trades else None,
            "stale_quote_trade_count": len(stale),
            "stale_quote_premium_usd": sum(float(trade.get("price", 0) or 0) *
                                            float(trade.get("amount", 0) or 0) *
                                            float(trade.get("multiplier", 0) or 0)
                                            for trade in severely_stale),
            "severely_stale_quote_share": len(severely_stale) / len(trades) if trades else None,
            "classification_quality": (
                (classified.get("classification_coverage") or 0) * (1 - len(stale) / len(trades))
                if trades else None
            ),
            "stale_quote_threshold_ms": 2000,
            "max_high_confidence_quote_age_ms": 500,
            "max_usable_quote_age_ms": 2000,
            "delta_coverage": session.get("delta_coverage"),
            "vega_unit_coverage": session.get("vega_unit_coverage"),
            "gamma_coverage": session.get("gamma_coverage"),
            "multiplier_coverage": session.get("multiplier_coverage"),
            "missing_multiplier_count": session.get("missing_multiplier_trades"),
            "missing_underlying_price_for_delta_count": session.get("delta_missing_spot_trades"),
            "missing_delta_behavior": "EXCLUDED",
            "missing_vega_unit_behavior": "MISSING_VEGA_UNIT_EXCLUDED",
        },
        "definitions": {
            "ncp_quote": "call premium executed at ask minus call premium executed at bid; midpoint/unknown excluded",
            "npp_quote": "put premium executed at ask minus put premium executed at bid; midpoint/unknown excluded",
            "classified_call_net_premium": "classifier buy-initiated call premium minus classifier sell-initiated call premium",
            "classified_put_net_premium": "classifier buy-initiated put premium minus classifier sell-initiated put premium",
            "gross_taker_net_premium": "call net premium plus put net premium",
            "directional_net_premium": "call net premium minus put net premium",
            "net_premium_usd": "DEPRECATED alias of gross_taker_net_premium_usd",
            "greek_sign": "option taker buy positive; option taker sell negative; delta retains option delta sign",
            "contract_multiplier": "verified provider/chain multiplier; 100 fallback only for non-adjusted standard US contracts",
        },
    }
