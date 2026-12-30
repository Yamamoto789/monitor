# monitor-sources

This blocking Rust library supplies the public data used by the leverage, market structure and positioning APIs. Production code calls curl and runs all parsing and calculations in Rust. Python is used only by the offline differential test.

## Integration

Call `monitor_sources::handle(root, path, query)` on a blocking worker after the host's cache lookup. The return type is `Result<Option<serde_json::Value>, String>`. A handled response includes provider-level failures. `Ok(None)` leaves an unknown path or disabled fetch to the host. Values `0`, `false` and `no` disable fetching. The library neither writes snapshots nor maintains a second cache.

- `/api/options/leverage-series` defaults to KR_EQUITY. The host caches the Korean dashboard for 600 seconds and the US dashboard by uppercase symbol for 3600 seconds. The US default symbol is SPX. The host implements US refresh. The Korean request runs five independent jobs and keeps endpoint-level failures, stale health and current ETF overrides. The US request uses the FINRA workbook and six annual CFTC TFF files. Per-year errors do not invalidate remaining history.
- `/api/market-structure/summary` defaults to US_EQUITY. The host caches by market, symbol and fetch flag for 1800 seconds in the US or 600 seconds in Korea. Use `monitor_structure::project` for other views. US structure combines the FINRA table, historical TFF observations and an optional existing mechanical last-success snapshot with a nonempty CTA object. Configured channels are evaluated by monitor-structure. The US historical positioning calculation deduplicates overlapping dates, while the dashboard retains each annual aggregate.
- `/api/options/positioning` validates the request with monitor-structure and selects public sources from the configured market profile. It uses current TFF data, FINRA monthly balances and the KimPremium summary and series as appropriate. Per-source errors are passed through monitor-structure. The separate LETF dataset and `/api/v1/leverage/` projections remain with monitor-leverage.

The release calendar is read from `config/cftc_release_calendar.json` under the supplied root. Protected dates with no exception mapping are excluded from US chart columns and reported in provider errors. FINRA excludes the current New York month and uses the earlier of receipt and the conservative month-end plus 30 days estimate. The fixed descriptive sections in `src/us_metadata.json` mirror the Python dashboard.

## Transport and file formats

Provider URLs are internal constants, with just the UTC year substituted for annual CFTC files. curl runs with config loading disabled, HTTPS only, normal certificate validation, no redirects, a six-second connection timeout and a 15-second total timeout (20 seconds for annual files and workbooks). Each response is capped at 16 MiB, including when the server omits Content-Length. At most five transfers run per request. Transport errors omit raw stderr.

The ZIP reader supports stored or deflated ZIP32 entries, checks the member length and CRC and limits decompressed data to 32 MiB per selected member. It reads only the first TFF text entry or the FINRA first worksheet in memory. The worksheet reader supports inline strings and cached cell values in columns A–D. Changes to provider formatting, redirects, shared-string dates or other archive formats may require adapter updates.

## Offline checks

Run inside this crate with cached dependencies.

```sh
cargo fmt --check
cargo clippy --offline --locked --all-targets -- -D warnings
cargo test --offline --locked
```

Run `npm run test:parity` at project root with Python 3.10 or later. The synthetic test generates disposable HTML, spreadsheet, annual ZIP, current TFF, JSON and configuration fixtures. It compares five US and four Korean dashboard cases with the Python reference recursively, checking numbers within `1e-10 * max(1, abs(expected))`. It also checks the observation transformations, failed years, malformed archives, source selection, market-cap errors and no-fetch paths. The full structure dispatch assertions are skipped if MARKET_STRUCTURE_CSV is set to avoid consulting external inputs. The test never calls the network transport.
