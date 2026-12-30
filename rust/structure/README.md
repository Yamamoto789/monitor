# monitor-structure

This Rust library implements the US and Korean market-structure summaries, their 17 projection routes (including the dynamic channel route), and the independent options positioning context. The host owns acquisition, snapshot persistence, HTTP responses and caching. The library does no networking and invokes no Python in production.

## Dispatch

- `handle(root, path, query)` accepts a project root, full API path and a string map. It reads market configuration under `root/config`. A successful native response is `Ok(Some(value))`. Invalid requests return `Err(message)`. Unsupported routes and requests requiring missing live providers return `Ok(None)` so the host can choose its fallback.
- `project(path, query, payload)` takes an assembled summary. Group routes must use a summary from the group’s market. The channel ID comes from the last path segment. Cache the summary by market, uppercased symbol and public-fetch flag before projection. The Python TTLs are 600 seconds for Korea and 1800 seconds for the US.
- `fetch=0`, `false` or `no` disables public acquisition. The default is enabled. With public acquisition disabled, configured channels are still computed. Profiles without public jobs also work with the default fetch policy.
- `build_market_structure(root, market, symbol, providers, cutoff)` evaluates freshness and publication visibility at a UTC cutoff. Use an end-of-day UTC cutoff for historical dates. Missing observations remain null, and stale observations retain their dates and caveats. A configured channel failure cannot erase a working public observation.
- `build_positioning_context` enriches observation records using supplied source statuses, history and unwind thresholds. It does not produce option direction probabilities.

## Trusted inputs

`config/market_structure_inputs.json` controls the optional long-form CSV via `enabled` and `csv_path`. A nonempty `MARKET_STRUCTURE_CSV` takes precedence. Relative paths resolve against the project root. Source metadata and market profiles come from `config/positioning_sources.json` and `config/positioning_params.json`. Never accept file paths or provider results from request parameters.

`handle_with_sources(root, path, query, inputs)` accepts an additional trusted JSON object. For each required source, supply the data below or an explicit error string under `inputs.errors[source_key]`. Missing jobs fall back to the host. Explicit provider failures produce channel-local errors.

- US structure takes `us_margin` and `us_cftc_equity_futures` observation arrays plus an optional validated `mechanical_snapshot` object for CTA and leveraged ETFs.
- Korean structure takes a `kimpremium` dashboard object with aligned `series` columns, optional `etf`, `component_status` and `data_health`.
- Positioning takes observation arrays named `cftc_tff`, `finra_margin` and `kimpremium_public_api` according to the market profile. Alternatively, `finra_rows` and a `kimpremium` object containing `summary` and `series` are converted directly. Optional `csv_observations` come from `sources::positioning_csv`. Public jobs are processed in fixed catalog order, while Python completes its jobs concurrently.

The `sources` module converts FINRA monthly rows in newest-first USD order, KimPremium columns, and current or historical CFTC TFF data. Pass decompressed TFF text to `tff_contracts`, then pass the selected records and the release calendar's `semiweekly_start` to `cftc`. Historical CFTC observations use a trailing five-calendar-year window. The host supplies transport, ZIP extraction, FINRA HTML table extraction and the validated mechanical snapshot. The crate never substitutes sample data or enables a feed.

## Verification

Run these commands in this directory with the dependencies cached.

```sh
cargo fmt --check
cargo clippy --offline --locked --all-targets -- -D warnings
cargo test --offline --locked
```

Run `npm run test:parity` at project root. The differential test uses the repository Python reference modules with Python 3.10 or newer. It writes only disposable synthetic configurations and CSVs inside the crate. It exercises 21 individual channels, 13 market groups, three shared projections for each market, the summaries, provider transformations, positioning and error isolation. It compares full JSON recursively, validates generated timestamps separately, and allows numeric error up to `1e-10 * max(1, abs(expected))`. The catalog in `src/catalog.json` mirrors the Python channel definitions, semantics, evidence and index symbols. Run the parity suite after either catalog changes.
