# monitor-models

Native Rust mechanical-flow analytics and historical validation. The host supplies observations, source warnings, a model clock and prior snapshots. The library does no I/O. Parameters, universes and holidays are embedded from the project's `config` directory at build time.

Use `monitor_models::evaluate(request: serde_json::Value) -> Result<serde_json::Value, String>`, or pipe one JSON object into the CLI. It writes the result as JSON and exits nonzero on invalid input. From this directory run

```sh
cargo build --release --locked
echo '{"op":"symbols"}' | target/release/monitor-models
echo '{"op":"rebalance","aum_usd":1000000,"leverage":3,"underlying_return":-0.01}' | target/release/monitor-models
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
```

The optional parity suite uses the existing Python reference with synthetic prices, CSV and archived observations. Run `npm run test:parity` at project root. The reference is only needed for differential testing.

## Operations

- `symbols` or `monitor_models::symbols()` returns the ordered set of configured securities and benchmarks. `snapshot` accepts `now` (RFC 3339), `histories` keyed by symbol, `etf` (leveraged ETF view), optional `leverage`, `previous_snapshot`, `warnings` and `etf_error`. Provide completed bars with date, close, high, low, volume and source. SPX, SPY, SPHB, SPLV, SOXX, QQQ, IWM and VIX are required. Other missing securities reduce coverage. Supply at least 253 SPX closes for the default CTA horizons. Optional `as_of` caps prices by ISO date. For historical replay, also supply the matching clock, provider vintages and previous snapshot.
- `cta` and `cta_scenarios` take `prices` and optional `params`. `cta_series` and `liquidity` take `bars`. `price_deleveraging` takes `spx`, `assets` and `stock_matrix`. `momentum` uses `series` of symbol to date to close, plus `universe`. `rotation` uses `histories` of symbol to date to bar, plus a versioned `universe` and optional `as_of`.
- `freshness` uses `published_at`, `policy` and `now`. `leverage_layers` uses `leverage`, `etf`, `price_deleveraging` and `now`. `current` combines `cta`, `etf`, `liquidity`, `momentum`, `rotation` and `leverage_layers`. `scenarios` needs `prices`, `etf`, `leverage_layers` and `current_state`. `quote_baseline` validates a saved `snapshot`.
- `momentum_view` accepts an API `path`, `symbol`, `mechanical` snapshot and `options_intelligence`. The forward-options projection returns one batch row. The host handles concurrency and errors. `momentum_event` compares a `contract` with `previous`. `cross_strategy` evaluates independent evidence.
- `pressure` takes FRED CSV `text` and `cutoff`. `seven` takes `cutoff` and `inputs` holding CSV strings named `market`, `sectors`, `SOFR`, `IORB`, `UPRO` and `SPXU`. Default `count` is 126. Zero requests up to 2,500 observations. Only the final 126 score rows and eligible intraday statistics belong on the public dashboard. Keep `history` private because it contains prices and assets.
- `study`, `calibration`, `comparison` and `prospective` take ascending `history` from `seven`. For comparison add daily `signals`. For prospective evaluation add `records` of [signal date, archived timestamp, baseline, candidate]. `native_signals` takes records of [observation timestamp, archival timestamp, metrics JSON string]. `split_csv` takes two-sided GEX `text`, while `net_study` takes signed net GEX `text` and `history`.
- `point_in_time` takes `observations`, `model_date`, `value_key`. `validation` takes `spx`, `spy` and optional `leverage`. `backtest` takes `model_rows` and `price_bars`. `leadership_backtest` takes `snapshot_rows`, `price_histories`, `benchmark_history` and optional `horizon`. Date-only releases become available at UTC end of day. Historical validation remains partial until the omitted point-in-time inputs have been captured.
