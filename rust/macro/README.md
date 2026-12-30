# monitor-macro

Native Rust implementation of the independent macro liquidity and yen carry models. The library and JSON evaluator use the project configuration and a static formula catalog. They do not start Python or a server.

## Integration

- `handle(root, path, query)` handles `/api/options/macro-liquidity`. It validates the optional finite `mechanical_score` in [0,100] before any I/O. Other paths return `Ok(None)`.
- The default route loads public data via the system `curl` executable and six fixed HTTPS feed groups. They cover 18 FRED CSV series, NY Fed repo results, Cboe VIX and VIX3M, CFE VX settlements, Japan MOF yields and BOJ TONAR and policy context. The transport disables curl configuration, rejects redirects and incomplete transfers, limits each response to 16 MiB and shares a five-second provider deadline. It requires no API keys. FRED CSV is current-vintage with modeled release lags. Japan and Federal Reserve calendars cover 2000–2099.
- `fetch=0`, `false` or `no` disables fetching and capture. Offline and live caches are independent, with a 30-second TTL for unavailable results and 1,800 seconds otherwise. Daily captures use `MACRO_SCORE_HISTORY_PATH` or the project root's `runtime/macro_score_history.json`. Unreadable histories are preserved and surfaced via warnings.
- `cross_regime(mechanical, score, thresholds)` returns the two-axis matrix independently of the API. A missing axis yields an unavailable state. The separate `cross_asset_deleveraging_resonance` function computes the five-channel interaction.
- `build_macro_snapshot(root, input)` evaluates caller-supplied observations. The root is the monitor project directory. It reads `macro_liquidity_params.json`, `yen_carry_params.json` and `market_holidays.json` under `config/`, using the copies embedded at build time when absent. Compile the crate in its repository location. Formula metadata in `src/methodology.json` is extracted only from static source literals by `python3 -B tests/export_metadata.py`. Parameter values and observation-dependent results are computed at runtime.

## Offline evaluation

Run these commands from the crate directory. Supply a JSON object on standard input.

```sh
cargo build --offline --locked
target/debug/monitor-macro ../.. < supplied-input.json
```

The default operation is `snapshot`. The input fields follow the normalized Python snapshot arguments.

- `as_of` accepts an ISO timestamp with offset, a naive UTC timestamp or a date interpreted at end of day UTC. Omission uses the current UTC time. For deterministic replay always supply the timestamp. `generated_at` is the time of evaluation.
- `series` maps each FRED ID to a list of rows. A usable row has `status` equal to `AVAILABLE`, a finite `value`, `series_id`, `observation_date`, and a publication timestamp in `available_at` or `published_at`. Preserve provider fields including `quality`, `metadata.fresh_days`, `units`, `frequency`, and publication policy for accurate weighting and diagnostics.
- `srf_rows` holds daily NY Fed aggregates in USD millions. `volatility` supplies `vix`, `vix3m`, `vx_contracts` and an optional `historical_roll_rule`. Only standard-month contracts from the latest eligible curve enter the VX ratios.
- `japan` supplies `boj_policy`, `tonar`, `jp2y`, `jp5y`, `jp10y`, `jp30y` as rows or lists and optional `provider_health`. As in Python with public fetching disabled, omitted Japan input disables the Japan feeds. Supply an empty object to keep Japan series already present in `series`.
- `macro_history` and `yen_history` are arrays of dated score records. Direction requires the exact prior session in the configured US calendar. `previous_score` changes the one-step score difference only. An explicit `portfolio` enables standardized duration and FX estimates for that portfolio. No portfolio is inferred.
- `operation` also accepts `api` with a string-valued `query` map, `cross_regime` with `mechanical_score`, `macro_score`, `thresholds`, or `hash` with a `components` object.

## Provider and history boundaries

`providers::ProviderPool::collect` accepts an injected callback for each normalized source. FRED returns `[series, warnings]`, NY Fed returns an array, and the Cboe indices, VX, Japan MOF and BOJ callbacks return objects. `providers::fred_series` provides parallel per-series collection for the 18 configured FRED IDs. Pass the pool result to `build_macro_snapshot`. The optional offline CLI operation `provider_snapshot` accepts an `as_of` and a `providers` map keyed by `fred`, `nyfed_srf`, `cboe_indices`, `cboe_vx`, `japan_mof`, and `japan_boj`. String values represent fetch errors.

Reuse one pool between calls to preserve the 60-second circuit breaker, one recovery probe, last successful payloads and per-series FRED fallback. Workers must respect their timeout. The coordinator discards late results and never lets them update state. Missing rows are represented as empty lists inside the provider adapter. The public snapshot retains unavailable fields and provider diagnostics. The production route connects this adapter to the native parsers in `src/live.rs`. The CLI stays offline and returns null for live API requests.

`history::capture_live` is an explicit library operation for a trusted live caller only. It checks today's UTC date, deduplicates economic inputs by SHA-256, refuses lower same-day coverage, keeps 2,520 records per series and replaces the file atomically. The caller must ensure the source is live. The offline CLI never calls this function. Its lock coordinates writers within one process. Do not run concurrent independent history writers.

## Verification

```sh
cargo fmt --check
cargo test --offline --locked
cargo clippy --offline --locked --all-targets -- -D warnings
cargo build --offline --locked
```

The native tests inject synthetic raw provider responses, including delayed releases, missing settlements and holiday boundaries. Run `npm run test:parity` at project root for the Python comparison. The parity suite generates synthetic observations in memory, blocks socket connections, patches all six upstream fetchers, and uses isolated history under the crate's target directory. It recursively compares Python and Rust keys, list order, strings, booleans, nulls and numerical results with absolute and relative tolerance of 1e-10. Generated provider timestamps are validated separately. The API test fixes the Python clock to the Rust evaluation time. The SHA-256 test compares canonical serialization of identical inputs. Independently recomputed floating-point metrics can differ in the last digits, so hashes of independently recomputed payloads are not guaranteed to match.
