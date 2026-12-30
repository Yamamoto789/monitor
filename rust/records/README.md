# monitor-records

The Rust library serves five read-only options routes and attaches settled post-close reviews. The separate monitor-calibration executable can acquire reports through the native host and save calibration records. Production code uses no Python.

Call `monitor_records::handle(root, path, query, report)` with the project root and a full path. It returns `Ok(Some(value))` for a response, `Ok(None)` for an unknown path or a missing required report, and `Err(message)` for invalid requests or failed reads. All five routes require a symbol. Only ASCII letters, digits, dots, underscores and hyphens are accepted. The library uppercases the symbol before lookup and rejects standalone dot segments.

- `/api/options/calibration` reads `calibration/<SYMBOL>.jsonl` line by line and scores settled observations overall and by regime.
- `/api/options/forecast` returns an unsettled JSON observation. The host supplies a full active-chain report, sets download headers and serializes the response. Pass the original DTE query to this function so the requested structural scope is recorded. Do not apply that filter when acquiring the report.
- `/api/options/fingerprint` uses the supplied full-chain report for the fingerprint. Percentiles compare the latest saved snapshot with saved history, with at least five observations per feature.
- `/api/options/similar` ranks earlier snapshots against the latest saved snapshot when ten snapshots are available. It defaults to five matches.
- `/api/options/diff` compares consecutive records in the configured window. It distinguishes missing contracts from observed zero OI. GEX migration classifications describe candidates, without inferring observed position transfers.

Snapshot paths are `snapshots/<run>/<SYMBOL>.json`. Run names sort lexically. Fingerprint history skips corrupt captures. Diff surfaces malformed JSON to avoid silently crossing gaps. Configuration comes from `config/timeseries_params.json` and `config/market_holidays.json`. If absent, the library uses the original algorithm defaults and regular market expiry times.

## Forecast collection and settlement

Run these commands from the project root. The first two build the collector and the native host. Listing reads the schedule and local file status without acquiring quotes or creating records.

```sh
cargo build --release --locked --manifest-path rust/records/Cargo.toml --bin monitor-calibration
cargo build --release --locked --manifest-path rust/monitor/Cargo.toml --bin macro-monitor
rust/records/target/release/monitor-calibration --list
```

The project directory defaults to `MONITOR_ROOT` or the working directory. Pass `--root PROJECT` before the action to override it. The collector uses a sibling `macro-monitor` binary, then searches the host crate’s matching build profile. Set `MONITOR_BIN` to select an explicit host executable.

- `--once` runs eligible jobs in `config/calibration_schedule.json`. This is the default. A failed job leaves the other jobs eligible and gives the one-shot command a nonzero exit status.
- `--loop [SECONDS]` repeats in the foreground every 600 seconds by default. Stop it with Ctrl+C.
- `record [SYMBOL]` and `settle [SYMBOL]` limit execution to one action and optionally one symbol. Both respect the configured local exchange clock, weekdays and existing files.

Only due jobs acquire quotes, using the configured source through the host’s `snapshot` operation. This may contact a provider. Unsupported sources fail explicitly. The collector rejects unavailable or stale intraday forecasts. It freezes the forecast in `calibration/pending/`, excluding already-touched levels. After the scheduled close it checks that source and forecast dates match and scores future touches from the session high and low.

Each symbol has one writer lock. A successful settlement updates `calibration/<SYMBOL>.jsonl`, publishes the per-day file in `calibration/settled/` and removes the pending observation. An interrupted write after the journal commit can be completed from the matching row without reacquiring quotes. Run only one implementation of the scheduler for a given directory.

Call `monitor_records::attach_post_close_review(root, &mut report)` to attach the last matching settled forecast to a closed session. It checks the daily file first and then the journal. Open sessions remain unchanged.

## Offline checks

Run in this directory with the cached toolchain and dependencies.

```sh
cargo fmt --check
cargo clippy --locked --offline --all-targets -- -D warnings
cargo test --locked --offline -- --nocapture
```

Run `npm run test:parity` at project root. The differential test uses Python 3.10+ and the original source modules as a reference. It substitutes the runtime and report provider before loading the handlers. Tests use temporary directories with synthetic snapshots, calibration rows and configuration files. The CLI test substitutes a local fixture process for the host. The test compares response fields, arrays, errors and descriptions, allowing numeric roundoff and checking the generated UTC timestamp separately.
