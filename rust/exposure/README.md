# monitor-exposure

Standalone Rust library for the SPX CSV upload and public SPX reports. Pass the monitor project root to each function. The library reads the existing JSON settings in `config/`. Its runtime has no Python dependency.

## Integration

- `monitor_exposure::csv_chain(root, body)` returns a validated standard SPX chain for the full analysis service. Its export header is ineligible for intraday signals or the quote archive.

- `monitor_exposure::analyze_csv(root, body, dealer)` returns `Result<serde_json::Value, String>`. The host checks POST origin, content type and length. The library also enforces 1 byte through 12 MiB. The upload stays in memory and never triggers a provider request, a cache write or an archive write.
- `monitor_exposure::handle(root, path, query)` takes a full path and a `HashMap<String, String>` by reference. It handles `/api/options/occ` and `/api/options/spx-estimate`. Other paths return `Ok(None)` for host routing. Call it from a blocking worker. It accepts SPX and an optional `expiration` on the estimate route.
- Public GETs invoke system `curl` against fixed HTTPS endpoints for OCC and FlashAlpha. The arguments disable curlrc, restrict redirects to HTTPS, and limit time and response size. The cache retains one report per endpoint for 900 seconds, keyed by project root and completed US session. Unavailable and stale fallback statuses use 30 seconds. An estimate with a different expiration reuses the same report.
- On failure, the public routes may read point-in-time revisions under `runtime/validation/occ_{oi,volume}/YYYY-MM-DD.json`. Only SPX records for the latest completed session with eligible retrieval and publication timestamps qualify. No surface means OI only. Estimates never represent a quote chain.

## Calculation boundaries

The CSV path validates paired OCC symbols, checks the New York export time and session calendar, and rejects stale sessions, future times and duplicate IDs. SPX settles at 09:30 Eastern and SPXW follows the configured close. Tenors use elapsed UTC seconds on ACT/365. Only usable quotes enter data quality. Zero OI remains visible in that count and contributes no exposure.

The calculation projects the fields returned by Python's `monitor_api.spx.analyze_csv`. It omits intermediate delta, moneyness, skew, charm, rolloff and ranking calculations unused by that response. The two signed model keys resolve to the same assumed long-call/short-put model. Unsigned gamma carries no dealer direction. CSV lacks dealer signs and market liquidity inputs, so supplied-sign mode is rejected and liquidity-dependent risk values remain null.

This crate does not acquire private provider chains, implement the general options intelligence API or handle DTE repricing. It sanitizes transport errors, uses bounded numeric types, and may phrase malformed input errors differently from Python. Contract-level parity is tested on synthetic data. Live feed availability, provider format changes and HTTP host routing require separate verification.

## Offline verification

Run from this directory with dependencies cached.

```sh
cargo fmt --check
cargo test --locked --offline
cargo clippy --locked --offline --all-targets -- -D warnings
```

Run `npm run test:parity` at project root for the optional differential tests with Python 3.10 or later. The two Python scripts are test-only references. They freeze clocks, construct synthetic inputs and block HTTP. Rust tests inject provider replies and build temporary synthetic revision stores. The comparisons traverse every output key and list element, using a numeric tolerance of `1e-12 * max(1, abs(expected))`.
