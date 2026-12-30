"""Records that cross module boundaries in the market-structure backend."""

from __future__ import annotations

from typing import Any, NamedTuple, TypedDict


# ``LeverageChannelResult.to_dict()``: that dataclass is the schema and validator.
Channel = dict[str, Any]


class ChannelSpec(NamedTuple):
    channel_id: str
    name: str
    participant: str
    transmission: str
    source_name: str
    source_type: str


class ChannelError(TypedDict):
    channel_id: str
    message: str


class _MetricObservationKey(TypedDict):
    metric_id: str


class MetricObservation(_MetricObservationKey, total=False):
    """One FINRA or CFTC metric; ``history`` excludes the current value."""
    value: float | None
    history: list[float]
    as_of: str
    frequency: str
    components: dict[str, float | None]
    contracts: list[str]
    historical_percentile: float | None  # 0-1
    zscore: float | None
    equity_ls_beta_proxy: float | None
    limitations: list[str]


class _InputRowKey(TypedDict):
    metric: str
    as_of: str
    value: float


class InputRow(_InputRowKey, total=False):
    channel_id: str
    market: str
    frequency: str
    source_name: str
    methodology_type: str
    limitations: list[str]
    entity: str  # "aggregate" when the supplier does not split the population
    unit: str | None
    published_at: str


class _ConfiguredPayloadKey(TypedDict):
    market: str
    rows: list[InputRow]


class ConfiguredPayload(_ConfiguredPayloadKey, total=False):
    """One channel of ``load_market_structure_csv`` or an injected equivalent."""
    channel_id: str
    source_name: str
    frequency: str
    methodology_type: str
    limitations: list[str]


class ConfiguredInputs(TypedDict, total=False):
    schema_version: str
    path: str
    channels: dict[str, ConfiguredPayload]
    errors: dict[str, list[str]]


class KoreaPayload(TypedDict, total=False):
    """The parts of the KimPremium dashboard payload used here.

    ``series`` is columnar: every column aligns with the dates in ``d`` and may
    hold nulls. Ratio columns are in percent.
    """
    series: dict[str, list]
    etf: dict[str, Any]
    component_status: dict[str, dict[str, Any]]
    data_health: dict[str, Any]
