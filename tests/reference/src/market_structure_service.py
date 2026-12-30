"""Partial-failure orchestration for market-structure APIs."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

from market_structure import (
    AVAILABLE_STATUSES, coverage_assessment, generate_narrative, parse_as_of, stale_days,
    staleness_note,
)
from structure.catalog import (  # US_CHANNELS and KR_CHANNELS are re-exported for callers
    CHANNELS_BY_MARKET, INDEX_SYMBOLS, KR_CHANNELS as KR_CHANNELS, US_CHANNELS as US_CHANNELS, failed_channel,
    placeholder_channel,
)
from structure.configured import configured_channel, configured_spec, visible_rows
from structure.contracts import Channel, ChannelError, ChannelSpec, ConfiguredInputs
from structure.korea import PUBLIC_CHANNEL_IDS as KOREA_PUBLIC_IDS, korea_channels
from structure.us import (
    cftc_channel, finra_channel, mechanical_snapshot_channels as _mechanical_snapshot_channels,
)


ROOT_DIR = Path(__file__).resolve().parents[1]
Fetchers = dict[str, Callable]


def _load_configured_inputs() -> ConfiguredInputs:
    config_path = ROOT_DIR / "config" / "market_structure_inputs.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    environment_path = os.environ.get("MARKET_STRUCTURE_CSV")
    selected = environment_path or config.get("csv_path")
    if not selected or (not environment_path and not config.get("enabled")):
        return {"channels": {}, "errors": {}}
    selected_path = Path(selected)
    if not selected_path.is_absolute():
        selected_path = ROOT_DIR / selected_path
    from data_sources.market_structure_csv import load_market_structure_csv
    return load_market_structure_csv(selected_path)


def _default_fetchers() -> Fetchers:
    from data_sources.finra_margin import fetch_observations as fetch_finra
    from data_sources.kimpremium import fetch_dashboard_payload as fetch_korea
    from data_sources.us_leverage import fetch_cftc_historical_observations
    return {"us_margin": fetch_finra, "us_cftc_equity_futures": fetch_cftc_historical_observations,
            "kimpremium": fetch_korea}


class _Assembly:
    """One market's channels, each replaced independently as sources succeed or fail."""

    def __init__(self, market: str, symbol: str, evaluation_day: date):
        self.market, self.symbol, self.evaluation_day = market, symbol, evaluation_day
        self.specs: list[ChannelSpec] = CHANNELS_BY_MARKET[market]
        self.by_id = {spec.channel_id: spec for spec in self.specs}
        self.channels: dict[str, Channel] = {
            spec.channel_id: placeholder_channel(spec, market, symbol) for spec in self.specs}
        self.errors: list[ChannelError] = []

    def error(self, channel_id: str, message: str) -> None:
        self.errors.append({"channel_id": channel_id, "message": message})

    def _fail(self, spec: ChannelSpec, methodology: str, messages: list[str]) -> None:
        self.channels[spec.channel_id] = failed_channel(
            spec, self.market, self.symbol, methodology, messages)

    def _fail_configured(self, spec: ChannelSpec, messages: list[str]) -> None:
        """A bad optional input never displaces a working public source."""
        if self.channels[spec.channel_id]["status"] not in AVAILABLE_STATUSES:
            self._fail(spec, "configured_input_error", messages)

    def add_us_public(self, fetchers: Fetchers) -> None:
        builders = {"us_margin": finra_channel, "us_cftc_equity_futures": cftc_channel}
        with ThreadPoolExecutor(max_workers=len(builders)) as pool:
            pending = {channel_id: pool.submit(lambda key=channel_id: fetchers[key]())
                       for channel_id in builders}
        for channel_id, build in builders.items():
            spec = self.by_id[channel_id]
            try:
                self.channels[channel_id] = build(pending[channel_id].result(), spec, self.symbol)
            except Exception as exc:
                self.error(channel_id, str(exc))
                self._fail(spec, "provider_error", [str(exc)])

    def add_mechanical_snapshot(self, snapshot: dict) -> None:
        try:
            self.channels.update(_mechanical_snapshot_channels(snapshot, self.specs, self.symbol))
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            self.error("mechanical_snapshot", str(exc))

    def add_korea_public(self, fetchers: Fetchers) -> None:
        try:
            self.channels.update(korea_channels(fetchers["kimpremium"](), self.specs, self.symbol))
        except Exception as exc:
            self.error("kimpremium", str(exc))
            for channel_id in KOREA_PUBLIC_IDS:
                self._fail(self.by_id[channel_id], "provider_error", [str(exc)])

    def add_configured(self, configured: ConfiguredInputs, cutoff: datetime | None) -> None:
        for channel_id, payload in (configured.get("channels") or {}).items():
            spec = self.by_id.get(channel_id)
            if spec is None:
                continue
            if payload.get("market") != self.market:
                message = f"configured channel market {payload.get('market')} does not match {self.market}"
                self.error(channel_id, message)
                self._fail_configured(spec, [message])
                continue
            try:
                rows = visible_rows(payload, self.evaluation_day, cutoff=cutoff)
                if not rows:
                    raise ValueError("No configured observations available as of requested date")
                if len(rows) < len(payload["rows"]):
                    self.error(channel_id, "Excluded future or invalid dates")
                self.channels[channel_id] = configured_channel(
                    {**payload, "rows": rows}, spec, self.market, self.symbol)
            except Exception as exc:
                self.error(channel_id, f"configured input: {exc}")
                self._fail_configured(configured_spec(spec, payload), [str(exc)])
        for channel_id, messages in (configured.get("errors") or {}).items():
            if channel_id not in self.by_id and channel_id != "_configured_input":
                continue
            for message in messages:
                self.error(channel_id, f"configured input: {message}")
            if channel_id in self.by_id:
                self._fail_configured(self.by_id[channel_id], messages)

    def apply_freshness(self) -> None:
        for channel_id, channel in self.channels.items():
            observed = parse_as_of(channel["as_of"])
            if observed and observed > self.evaluation_day:
                self.error(channel_id, "Observation after requested date")
                self.channels[channel_id] = placeholder_channel(
                    self.by_id[channel_id], self.market, self.symbol)
                continue
            channel["stale_days"] = stale_days(channel["as_of"], self.evaluation_day)
            note = staleness_note(channel["status"], channel["frequency"], channel["stale_days"])
            if note:
                channel["status"] = "stale"
                channel["coverage_notes"].append(note)

    def response(self) -> dict:
        channels = list(self.channels.values())
        coverage = coverage_assessment(channels, len(self.specs))
        available = [channel for channel in channels if channel["status"] in AVAILABLE_STATUSES]
        # Native formats differ ("2026-11" is a month end), so compare dates, not text.
        as_of = max((channel["as_of"] for channel in available if parse_as_of(channel["as_of"])),
                    key=lambda text: parse_as_of(text) or date.min, default=None)
        narrative = generate_narrative(self.market, channels, coverage)
        single_stock = self.market == "US_EQUITY" and self.symbol not in INDEX_SYMBOLS
        return {
            "schema_version": "market-structure/1.0", "market": self.market, "symbol": self.symbol,
            "status": coverage["assessment_status"], "data": {"channels": channels},
            "metadata": {
                **coverage, "as_of": as_of,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "freshness_evaluated_as_of": self.evaluation_day.isoformat(),
                "symbol_scope": {
                    "requested_symbol": self.symbol,
                    "market_level_context": "US equity-index futures basket" if single_stock else "requested market/index",
                    "single_stock_crowding": "unavailable_without_validated_short_interest_options_and_leveraged_etf_inputs" if single_stock else "not_applicable",
                    "cftc_is_single_stock_positioning": False,
                },
                "experimental_public_proxy": {
                    "enabled": False, "components": {"FINRA": .60, "CFTC": .40},
                    "historically_calibrated": False,
                    "label": "experimental_public_proxy",
                    "warning": "Not whole-market leverage pressure or JPM leverage score.",
                },
            },
            "source": [channel["source_name"] for channel in available],
            "as_of": as_of,
            "warnings": ([] if coverage["aggregate_allowed"] else [
                "Insufficient coverage for a whole-market deleveraging completion percentage."
            ]),
            "limitations": narrative["limitations"], "errors": self.errors,
            "narrative": narrative,
        }


def build_market_structure(market: str, symbol: str | None = None, *, fetchers: Fetchers | None = None,
                           fetch_public: bool = True, configured_inputs: ConfiguredInputs | None = None,
                           as_of: str | None = None, mechanical_snapshot: dict | None = None) -> dict:
    market = market.upper()
    if market not in CHANNELS_BY_MARKET:
        raise ValueError("market-structure currently supports US_EQUITY and KR_EQUITY")
    symbol = symbol.upper() if symbol else ("SPX" if market == "US_EQUITY" else "KOSPI")
    now = datetime.now(timezone.utc)
    evaluation_day = parse_as_of(as_of) if as_of else now.date()
    if evaluation_day is None:
        raise ValueError("Invalid market structure as_of date")
    assembly = _Assembly(market, symbol, evaluation_day)
    if fetch_public:
        active = fetchers or _default_fetchers()
        if market == "US_EQUITY":
            assembly.add_us_public(active)
            if mechanical_snapshot is None and fetchers is None:
                from mechanical.snapshots import read_last_successful_snapshot
                mechanical_snapshot = read_last_successful_snapshot()
            if mechanical_snapshot:
                assembly.add_mechanical_snapshot(mechanical_snapshot)
        else:
            assembly.add_korea_public(active)
    if configured_inputs is None:
        try:
            configured_inputs = _load_configured_inputs()
        except Exception as exc:
            configured_inputs = {"errors": {"_configured_input": [str(exc)]}}
    assembly.add_configured(configured_inputs, now if evaluation_day >= now.date() else None)
    assembly.apply_freshness()
    return assembly.response()


def select_channel(payload: dict, channel_id: str) -> dict:
    channel = next((item for item in payload["data"]["channels"] if item["channel_id"] == channel_id), None)
    if channel is None:
        raise ValueError(f"unknown channel_id: {channel_id}")
    return {
        "data": channel, "status": channel["status"],
        "metadata": {"market": payload["market"], "symbol": payload["symbol"]},
        "source": channel["source_name"], "as_of": channel["as_of"],
        "warnings": channel["coverage_notes"], "limitations": channel["limitations"],
        "errors": payload.get("errors", []),
    }
