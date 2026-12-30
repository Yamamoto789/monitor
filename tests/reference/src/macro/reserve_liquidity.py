"""Bank-reserve scarcity and Fed balance-sheet liquidity proxy."""

from __future__ import annotations

from macro.core import change, component, direction, metric, percentile, pit


def calculate_reserve_scarcity(series: dict[str, list[dict]], as_of: str) -> dict:
    reserves, assets = pit(series.get("WRESBAL", []), as_of), pit(series.get("TLAACBW027SBOG", []), as_of)
    reserve_by_day = {row["observation_date"]: row for row in reserves}
    asset_by_day = {row["observation_date"]: row for row in assets}
    common = sorted(set(reserve_by_day) & set(asset_by_day))
    reserve_values = [float(row["value"]) for row in reserves]
    ratios = [(float(reserve_by_day[day]["value"]) / 1000) / float(asset_by_day[day]["value"])
              for day in common if float(asset_by_day[day]["value"])]
    if not reserve_values or not ratios:
        return component("Reserve Scarcity", None, direction_value="UNAVAILABLE", metrics={},
                         observations=reserves + assets, assumptions=[],
                         limitations=["WRESBAL and bank-assets history must overlap after publication-date filtering."])
    level_rank = percentile(reserve_values[-1], reserve_values[-520:])
    ratio_rank = percentile(ratios[-1], ratios[-520:])
    score = 100 - ((level_rank if level_rank is not None else 0) * .4
                   + (ratio_rank if ratio_rank is not None else 0) * .6)
    peak = max(reserve_values[-52:])
    metrics = {
        "reserve_level": metric(reserve_values[-1], reserve_values[-520:], units="USD millions",
                                direction_delta=change(reserve_values, 4), frequency="weekly", inverse_stress=True),
        "reserve_changes_usd_bn": {f"{weeks}w": (delta / 1000 if (delta := change(reserve_values, weeks)) is not None else None) for weeks in (1, 4, 13, 26)},
        "drawdown_from_52w_peak_pct": (reserve_values[-1] / peak - 1) * 100 if peak else None,
        "reserve_to_bank_assets": metric(ratios[-1], ratios[-520:], units="ratio",
                                         direction_delta=change(ratios, 4), frequency="weekly", inverse_stress=True),
        "formula": "(WRESBAL USD mn / 1000) / TLAACBW027SBOG USD bn",
    }
    return component("Reserve Scarcity", score, direction_value=direction(change(ratios, 4), inverse=True),
                     metrics=metrics, observations=[reserves[-1], assets[-1]],
                     assumptions=["Lower and falling reserve/assets is treated as higher scarcity stress."],
                     limitations=["Bank-assets and reserves are weekly and enter only after their publication dates."])


def calculate_fed_liquidity_proxy(series: dict[str, list[dict]], as_of: str) -> dict:
    walcl, tga, rrp = (pit(series.get(name, []), as_of) for name in ("WALCL", "WDTGAL", "RRPONTSYD"))
    tga_by_day = {row["observation_date"]: row for row in tga}
    rrp_by_day = {row["observation_date"]: row for row in rrp}
    rows = []
    for asset in walcl:
        day = asset["observation_date"]
        treasury = tga_by_day.get(day)
        repo = rrp_by_day.get(day)
        fallback = None
        if repo is None:
            previous = [key for key in rrp_by_day if key < day]
            if previous:
                fallback = max(previous)
                repo = rrp_by_day[fallback]
        if treasury and repo:
            value = float(asset["value"]) - float(treasury["value"]) - float(repo["value"]) * 1000
            rows.append({"date": day, "value_usd_mn": value, "asset": asset,
                         "tga": treasury, "rrp": repo, "rrp_alignment": "same_wednesday" if fallback is None else
                         f"previous_business_day:{fallback}"})
    sample = [row["value_usd_mn"] for row in rows]
    if not sample:
        return component("Fed Balance Sheet Liquidity Proxy", None, direction_value="UNAVAILABLE",
                         metrics={}, observations=walcl + tga + rrp,
                         assumptions=["WALCL and WDTGAL must align on Wednesday; RRP may use disclosed previous-business-day fallback."],
                         limitations=["This is a balance-sheet proxy, not official or true net liquidity."])
    changes = {f"{weeks}w": change(sample, weeks) for weeks in (1, 4, 13, 26)}
    change_rank = percentile(changes["13w"], [sample[index] - sample[index - 13]
                                              for index in range(13, len(sample))])
    score = 100 - change_rank if change_rank is not None else None
    latest = rows[-1]
    metrics = {
        "level_usd_mn": sample[-1], "changes_usd_mn": changes,
        "rate_of_change_13w_pct": (changes["13w"] / sample[-14] * 100
                                    if changes["13w"] is not None and sample[-14] else None),
        "level_percentile": percentile(sample[-1], sample[-520:]),
        "trend": direction(changes["4w"]), "rrp_alignment": latest["rrp_alignment"],
        "formula": "WALCL_mn - WDTGAL_mn - RRPONTSYD_bn * 1000",
        "components": {"walcl_usd_mn": latest["asset"]["value"],
                       "tga_usd_mn": latest["tga"]["value"], "rrp_usd_bn": latest["rrp"]["value"]},
    }
    return component("Fed Balance Sheet Liquidity Proxy", score,
                     direction_value=direction(changes["4w"]), metrics=metrics,
                     observations=[latest["asset"], latest["tga"], latest["rrp"]],
                     assumptions=["RRP is converted from USD billions to USD millions before subtraction."],
                     limitations=["This is a transparent proxy, not the Federal Reserve's official liquidity measure."])
