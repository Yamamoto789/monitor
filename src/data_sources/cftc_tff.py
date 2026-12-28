"""Official CFTC Traders in Financial Futures positioning adapter."""

from __future__ import annotations

from typing import Any
from collections.abc import Sequence
import csv
import io
import urllib.request
from data_sources.http_client import urlopen
from cftc_release_calendar import cftc_frequency


TFF_URL = "https://www.cftc.gov/dea/newcot/FinFutWk.txt"

# Official field order documented at:
# https://www.cftc.gov/MarketReports/CommitmentsofTraders/HistoricalViewable/cotvariablestfm.html
FIELD = {
    "market": 0,
    "report_date": 2,
    "open_interest": 7,
    "asset_long": 11,
    "asset_short": 12,
    "asset_spread": 13,
    "leveraged_long": 14,
    "leveraged_short": 15,
    "leveraged_spread": 16,
    "contract_code": 3,
}

SYMBOL_QUERIES = {
    "SPX": "S&P 500 CONSOLIDATED",
    "SPY": "S&P 500 CONSOLIDATED",
    "ES": "S&P 500 CONSOLIDATED",
    "NDX": "NASDAQ-100 CONSOLIDATED",
    "QQQ": "NASDAQ-100 CONSOLIDATED",
    "NQ": "NASDAQ-100 CONSOLIDATED",
    "DJIA": "DJIA CONSOLIDATED",
    "DIA": "DJIA CONSOLIDATED",
    "YM": "DJIA CONSOLIDATED",
    "VIX": "VIX FUTURES",
    "BTC": "BITCOIN",
    "ETH": "ETHER",
    "EUR": "EURO FX -",
    "JPY": "JAPANESE YEN -",
    "GBP": "BRITISH POUND -",
    "AUD": "AUSTRALIAN DOLLAR -",
    "CAD": "CANADIAN DOLLAR -",
    "ZN": "UST 10Y NOTE",
    "ZF": "UST 5Y NOTE",
    "ZB": "UST BOND",
}

US_EQUITY_CONTRACT_QUERIES = (
    "S&P 500 CONSOLIDATED",
    "NASDAQ-100 CONSOLIDATED",
    "DJIA CONSOLIDATED",
)


def _integer(value: Any) -> int | None:
    value = str(value).strip()
    if value in ("", "."):
        return None
    return int(value)


def parse_tff_csv(text: str, contract_query: str) -> dict:
    """Parse the headerless official weekly file and select the largest match."""
    rows: list[dict] = []
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 87 or contract_query.upper() not in row[FIELD["market"]].upper():
            continue
        open_interest = _integer(row[FIELD["open_interest"]])
        if not open_interest:
            continue
        rows.append({
            "market_name": row[FIELD["market"]].strip(),
            "report_date": row[FIELD["report_date"]].strip(),
            "contract_code": row[FIELD["contract_code"]].strip(),
            "open_interest": open_interest,
            "asset_long": _integer(row[FIELD["asset_long"]]),
            "asset_short": _integer(row[FIELD["asset_short"]]),
            "asset_spread": _integer(row[FIELD["asset_spread"]]),
            "leveraged_long": _integer(row[FIELD["leveraged_long"]]),
            "leveraged_short": _integer(row[FIELD["leveraged_short"]]),
            "leveraged_spread": _integer(row[FIELD["leveraged_spread"]]),
        })
    if not rows:
        raise ValueError(f"CFTC TFF 找不到合約: {contract_query}")
    return max(rows, key=lambda item: item["open_interest"])


def parse_tff_csv_many(text: str, contract_queries: Sequence[str] = US_EQUITY_CONTRACT_QUERIES) -> list[dict]:
    """Select the largest current TFF row for every requested index family."""
    selected = []
    for query in contract_queries:
        try:
            selected.append(parse_tff_csv(text, query))
        except ValueError:
            continue
    if not selected:
        raise ValueError("CFTC TFF 找不到美國主要股指合約")
    return selected


def to_observations(row: dict) -> list[dict]:
    oi = row["open_interest"]
    shared = {
        "as_of": row["report_date"],
        "frequency": cftc_frequency(row["report_date"]),
        "unit": "ratio_of_open_interest",
        "denominator": oi,
        "source_id": "cftc_tff",
        "observed_or_proxy": "observed_aggregate",
        "risk_direction": "two_sided_crowding",
        "contract": {
            "market_name": row["market_name"],
            "contract_code": row["contract_code"],
        },
        "limitations": [
            "倉位依 CFTC 正式日程發布，不能代表盤中持倉。",
            "分類是聚合的業務類別，不代表特定基金或交易動機。",
        ],
    }
    asset_net = row["asset_long"] - row["asset_short"]
    leveraged_net = row["leveraged_long"] - row["leveraged_short"]
    return [
        {
            **shared,
            "metric_id": "cftc.asset_manager_net_to_oi",
            "participant": "asset_manager_institutional",
            "channel": "futures_positioning",
            "value": asset_net / oi,
            "numerator": asset_net,
            "components": {
                "long": row["asset_long"], "short": row["asset_short"],
                "spread": row["asset_spread"],
            },
        },
        {
            **shared,
            "metric_id": "cftc.leveraged_funds_net_to_oi",
            "participant": "leveraged_funds",
            "channel": "futures_positioning",
            "value": leveraged_net / oi,
            "numerator": leveraged_net,
            "components": {
                "long": row["leveraged_long"], "short": row["leveraged_short"],
                "spread": row["leveraged_spread"],
            },
        },
        {
            **shared,
            "metric_id": "cftc.asset_manager_plus_leveraged_net_to_oi",
            "participant": "institutional_and_leveraged_funds",
            "channel": "futures_positioning",
            "value": (asset_net + leveraged_net) / oi,
            "numerator": asset_net + leveraged_net,
            "observed_or_proxy": "derived_from_observed_aggregates",
        },
    ]


def fetch_raw(url: str = TFF_URL, timeout: int = 15) -> str:
    request = urllib.request.Request(url, headers={
        "User-Agent": "options-intelligence-positioning/1.0 research"
    })
    with urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8-sig")


def fetch_observations(symbol: str, url: str = TFF_URL, timeout: int = 15) -> list[dict]:
    query = SYMBOL_QUERIES.get(symbol.upper())
    if not query:
        raise ValueError(f"CFTC TFF 尚未設定 {symbol} 的合約映射")
    return to_observations(parse_tff_csv(fetch_raw(url, timeout), query))


def fetch_us_equity_aggregate_observations(
    url: str = TFF_URL, timeout: int = 15,
) -> list[dict]:
    """Return a multi-index public futures proxy, never a single-stock position."""
    from market_structure import aggregate_cftc_contracts, equity_ls_beta_proxy

    rows = parse_tff_csv_many(fetch_raw(url, timeout))
    aggregated = aggregate_cftc_contracts(rows)
    if not aggregated:
        raise ValueError("CFTC 多合約聚合後無有效資料")
    row = aggregated[-1]
    shared = {
        "as_of": row["as_of"], "frequency": cftc_frequency(row["as_of"]),
        "unit": "ratio_of_open_interest", "source_id": "cftc_tff",
        "observed_or_proxy": "public_futures_positioning_proxy",
        "risk_direction": "two_sided_crowding", "contracts": row["contracts"],
        "limitations": [
            "多股指合約聚合的公開期貨代理，不是 JPM Prime Book。",
            "這是市場層級背景，不是任一單股的 CFTC 倉位。",
        ],
    }
    specs = (
        ("cftc.asset_manager_net_to_oi", "asset_manager_institutional", row["asset_manager_net_to_oi"]),
        ("cftc.leveraged_funds_net_to_oi", "leveraged_funds", row["leveraged_funds_net_to_oi"]),
        ("cftc.asset_manager_plus_leveraged_net_to_oi", "institutional_and_leveraged_funds", row["combined_net_to_oi"]),
    )
    result = []
    for metric_id, participant, value in specs:
        observation = {
            **shared, "metric_id": metric_id, "participant": participant,
            "channel": "equity_index_futures", "value": value,
            "components": {
                "gross_long_to_oi": row["gross_long_to_oi"],
                "gross_short_to_oi": row["gross_short_to_oi"],
                "spread_to_oi": row["spread_to_oi"],
                "open_interest": row["open_interest"],
            },
        }
        if metric_id.endswith("plus_leveraged_net_to_oi"):
            observation.update({"zscore": None, "historical_percentile": None,
                                "equity_ls_beta_proxy": equity_ls_beta_proxy(None)})
        result.append(observation)
    return result
