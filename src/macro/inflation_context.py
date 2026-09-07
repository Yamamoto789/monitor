"""Oil and breakeven context kept separate from causal market claims."""

from __future__ import annotations

from macro.core import change, component, direction, pct_change, pit


def calculate_inflation_context(series: dict[str, list[dict]], as_of: str) -> dict:
    oil, breakeven, nominal, real = (pit(series.get(name, []), as_of)
                                    for name in ("DCOILWTICO", "T10YIE", "DGS10", "DFII10"))
    oil_values = [float(row["value"]) for row in oil]
    metrics = {
        "wti": {"level_usd_per_barrel": oil_values[-1] if oil_values else None,
                "change_5d": pct_change(oil_values, 5), "change_20d": pct_change(oil_values, 20)},
    }
    for name, rows in (("breakeven_10y", breakeven), ("nominal_10y", nominal), ("real_10y", real)):
        sample = [float(row["value"]) for row in rows]
        metrics[name] = {"level_pct": sample[-1] if sample else None,
                         "change_5d_bps": change(sample, 5) * 100 if change(sample, 5) is not None else None,
                         "change_20d_bps": change(sample, 20) * 100 if change(sample, 20) is not None else None}
    observations = [rows[-1] for rows in (oil, breakeven, nominal, real) if rows]
    status = "AVAILABLE" if observations else "UNAVAILABLE"
    return component("Oil / Inflation Context", None, direction_value=direction(metrics["wti"]["change_5d"]),
                     metrics=metrics, observations=observations,
                     assumptions=["Context panel is deliberately excluded from the Macro Stress composite score."],
                     limitations=["Co-movement does not establish that oil caused yield or equity moves."], status=status)
