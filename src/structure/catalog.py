"""Registered channels and the one constructor every channel goes through."""

from __future__ import annotations

from typing import Any
from market_structure import LeverageChannelResult

from .contracts import Channel, ChannelSpec


US_CHANNELS: list[ChannelSpec] = [
    ChannelSpec("us_margin", "FINRA margin accounts", "Retail / customer margin", "margin_accounts", "FINRA", "public"),
    ChannelSpec("us_cftc_equity_futures", "CFTC equity-index futures aggregate", "Asset Managers / Leveraged Funds", "futures", "CFTC", "public"),
    ChannelSpec("us_leveraged_etfs", "US leveraged equity ETFs", "Leveraged ETF investors", "leveraged_etfs", "Issuer / licensed ETF data", "unavailable"),
    ChannelSpec("us_occ_retail_options", "OCC <10-lot opening-call imbalance", "Retail", "options", "OCC licensed granular data", "proprietary"),
    ChannelSpec("us_cta", "CTA / trend following", "CTA", "mechanical_rebalancing", "Market-price model", "proxy"),
    ChannelSpec("us_risk_parity", "Risk parity", "Risk Parity", "fund_leverage", "Licensed fund returns", "proprietary"),
    ChannelSpec("us_balanced_funds", "Balanced mutual funds", "Balanced Funds", "fund_flows", "Licensed fund returns", "proprietary"),
    ChannelSpec("us_fund_flows", "Mutual fund and ETF flows", "Long-only / Retail", "fund_flows", "ICI / Lipper", "proprietary"),
    ChannelSpec("us_short_interest", "Short interest and crowding", "Equity L/S", "short_interest", "FINRA / S3", "proprietary"),
    ChannelSpec("us_long_term_ledger", "Long-term equity demand / supply", "Pension / Insurance / SWF", "demand_supply", "FoF / issuance datasets", "unavailable"),
]

KR_CHANNELS: list[ChannelSpec] = [
    ChannelSpec("kr_margin", "Korea retail margin stock", "Retail", "margin_accounts", "KimPremium public API", "public"),
    ChannelSpec("kr_leveraged_etfs", "Korea leveraged ETF stock and flow", "Leveraged ETF investors", "leveraged_etfs", "KimPremium public API", "public"),
    ChannelSpec("kr_stress_events", "Korea forced-liquidation stress", "Retail", "forced_selling", "KimPremium public API", "public"),
    ChannelSpec("kr_capacity", "Korea broker and deposit capacity", "Retail / Brokers", "capacity", "KimPremium public API", "public"),
    ChannelSpec("kr_single_stock_futures", "Korean single-stock futures OI", "Foreign / Hedge Funds", "single_stock_futures", "KRX / KOSCOM", "unavailable"),
    ChannelSpec("kr_vkospi_vix", "VKOSPI / VIX confirmation", "Market", "volatility_confirmation", "KRX / Cboe", "unavailable"),
    ChannelSpec("kr_prime_book", "JPM Prime L/S book", "Equity L/S", "prime_brokerage", "JPM Prime Brokerage", "proprietary"),
    ChannelSpec("kr_hf_public_proxy", "Public hedge-fund / factor unwind proxy", "Equity L/S", "factor_unwind", "User-supplied factor series", "unavailable"),
    ChannelSpec("kr_foreign_flows", "Korea foreign cash and futures flows", "Foreign Investors", "fund_flows", "KRX / KOSCOM", "unavailable"),
    ChannelSpec("kr_breadth", "Korea breadth and concentration", "Market", "market_structure", "KRX constituents", "unavailable"),
    ChannelSpec("kr_fundamentals", "Korea fundamentals and valuation", "Long-only", "confirmation", "Consensus / market data", "proprietary"),
]


CHANNELS_BY_MARKET = {"US_EQUITY": US_CHANNELS, "KR_EQUITY": KR_CHANNELS}

INDEX_SYMBOLS = {"SPX", "SPY", "ES", "NDX", "QQQ", "NQ", "DJIA", "DIA", "YM"}

CHANNEL_SEMANTICS = {
    "us_margin": ("leverage_stock", "more_leverage"),
    "us_cftc_equity_futures": ("two_sided_positioning", "two_sided"),
    "us_leveraged_etfs": ("leverage_stock", "more_leverage"),
    "us_occ_retail_options": ("capital_flow", "more_call_demand"),
    "us_cta": ("two_sided_positioning", "directional"),
    "us_risk_parity": ("leverage_stock", "more_leverage"),
    "us_balanced_funds": ("two_sided_positioning", "higher_equity_beta"),
    "us_fund_flows": ("capital_flow", "more_inflow"),
    "us_short_interest": ("leverage_stock", "more_short_crowding"),
    "us_long_term_ledger": ("capital_flow", "more_net_demand"),
    "kr_margin": ("leverage_stock", "more_leverage"),
    "kr_leveraged_etfs": ("leverage_stock", "more_leverage"),
    "kr_stress_events": ("forced_deleveraging", "more_forced_deleveraging_pressure"),
    "kr_capacity": ("capacity", "capacity_improves"),
    "kr_vkospi_vix": ("stress_confirmation", "stress_worsens"),
    "kr_single_stock_futures": ("leverage_stock", "more_open_interest"),
    "kr_hf_public_proxy": ("two_sided_positioning", "context_dependent"),
    "kr_foreign_flows": ("capital_flow", "more_inflow"),
    "kr_breadth": ("stress_confirmation", "broader_participation"),
    "kr_fundamentals": ("stress_confirmation", "fundamentals_improve"),
}

REPORT_EVIDENCE = {
    "us_margin": [{"label": "JPM Flows & Liquidity, 15 Jul 2026, Figures 9-10",
                   "use": "net debit formula and market-cap normalization context"}],
    "us_cftc_equity_futures": [{"label": "JPM Flows & Liquidity, 15 Jul 2026, Figure 10",
                                "use": "AM + leveraged-fund net/OI z-score and beta mapping"}],
    "us_leveraged_etfs": [{"label": "JPM Flows & Liquidity, 15 Jul 2026, Figures 3-6",
                            "use": "AUM, market-cap intensity, capital flow and rebalancing separation"}],
    "us_occ_retail_options": [{"label": "JPM Flows & Liquidity, 15 Jul 2026, Figure 8",
                               "use": "<10-contract opening call buys minus opening sells"}],
    "us_cta": [{"label": "JPM Flows & Liquidity, 15 Jul 2026, Figure 11",
                "use": "five-index short/long momentum composite"}],
    "us_risk_parity": [{"label": "JPM Flows & Liquidity, 15 Jul 2026, Figures 7 and 12",
                        "use": "implied leverage and 42-day bivariate beta"}],
    "kr_leveraged_etfs": [{"label": "JPM Korea Equity Strategy, 29 Jul 2026, Figures 12-15",
                            "use": "ETF AUM/flows, VKOSPI/VIX and SSF monitoring sequence"}],
    "kr_margin": [{"label": "JPM Korea Equity Strategy, 29 Jul 2026, Figures 18-19",
                    "use": "margin stock and margin/market-cap capacity"}],
    "kr_stress_events": [{"label": "JPM Korea Equity Strategy, 29 Jul 2026, pp.1, 6",
                           "use": "deleveraging stress and retail buffer context"}],
    "kr_capacity": [{"label": "JPM Korea Equity Strategy, 29 Jul 2026, p.1",
                      "use": "cash, gains and assets as margin-call buffers"}],
    "kr_single_stock_futures": [{"label": "JPM Korea Equity Strategy, 29 Jul 2026, Figure 15",
                                  "use": "single-stock futures open-interest confirmation"}],
    "kr_vkospi_vix": [{"label": "JPM Korea Equity Strategy, 29 Jul 2026, Figures 13-14",
                        "use": "Korea-specific volatility stress confirmation"}],
    "kr_foreign_flows": [{"label": "JPM Korea Equity Strategy, 29 Jul 2026, Figures 20-22",
                            "use": "foreign cash/futures flows and concentration"}],
}


def make_channel(spec: ChannelSpec, market: str, symbol: str, status: str,
                 methodology: str, frequency: str = "unknown", **values: Any) -> Channel:
    change_semantics, higher_means = CHANNEL_SEMANTICS.get(
        spec.channel_id, ("stock", "context_dependent"))
    values.setdefault("evidence", REPORT_EVIDENCE.get(spec.channel_id, []))
    return LeverageChannelResult(
        market=market, symbol=symbol, channel_id=spec.channel_id, channel_name=spec.name,
        participant=spec.participant, transmission_channel=spec.transmission, status=status,
        source_name=spec.source_name, source_type=spec.source_type, methodology_type=methodology,
        frequency=frequency, change_semantics=change_semantics, higher_means=higher_means,
        **values,
    ).to_dict()


def placeholder_channel(spec: ChannelSpec, market: str, symbol: str) -> Channel:
    status = "proprietary_unavailable" if spec.source_type == "proprietary" else "public_unavailable"
    return make_channel(
        spec, market, symbol, status, "interface_only", confidence="none",
        coverage_notes=["provider contract is registered but no validated production series is configured"],
        limitations=["No value is emitted; zero is not used as an unavailable placeholder."],
    )


def failed_channel(spec: ChannelSpec, market: str, symbol: str, methodology: str,
                   messages: list[str]) -> Channel:
    return make_channel(spec, market, symbol, "error", methodology, limitations=list(messages))
