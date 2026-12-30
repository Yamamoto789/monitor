# monitor-analytics

Rust port of `main.run_from_raw` for one option chain that was already normalized. The host uses `monitor_providers::normalize` or a previously normalized snapshot matching the Python reference schema. The library reads JSON settings and the holiday calendar from `config/`. It makes no network calls and writes nothing.

## Integration

- `analyze(root, normalized, query)` evaluates against the current clock and returns `Result<Option<Value>, String>`. Recognized query keys are `dealer_model`, `source`, `trade_provider`, `playbook` and the DTE aliases. `context.source` wins over the query source.
- `analyze_at(root, normalized, query, evaluated)` takes a fixed clock. `None` selects snapshot mode.
- `dte_scenarios(root, report, hours, dealer_model)` is the repricing behind the DTE scenario route.
- Individual calculations are public in `exposure`, `levels`, `metrics`, `signals`, `intraday`, `surface`, `snapshot` and `dte`.

The normalized input can carry optional provider observations at its root.

| Inputs | Report calculations |
| --- | --- |
| `trades` or `enriched_trades`, `oi_history` | Trade-time Greek matching, quote/tick classification, sweeps and blocks, premium and Greek flow windows, candidate structures, subsequent OI validation and traded gamma |
| `open_close`, `open_close_metadata` or `directional_scope`, `historical_directional` | Provider-marked opening delta and vega, participant coverage and session persistence |
| `earnings_event`, `earnings_history`, `consensus` | First eligible expiry, ATM straddle, publication-filtered revisions, guidance and descriptive event history |
| `historical_options`, `benchmark_snapshots` | Trading-session OI/IV comparisons, skew ranks, relative index/sector/peer/basket surfaces and sector breadth |
| `research_history`, `research_peers`, `options_lead_days_history` | Time-of-day and cross-sectional anomalies, observed transition lead times |

Set `pit_mode` to `STRICT_RESEARCH_PIT` to exclude current and historical OI with unverified publication times from research components. For scoped reports, the library filters trades and open/close rows by expiry and suppresses history whose membership cannot be replayed under the chosen DTE scope.

The host resolves trade-provider and playbook requests, loads episode-store records into `options_lead_days_history`, and handles demo data and storage. The library returns `Ok(None)` for unresolved host requests, store objects/paths, unknown PIT modes or unsupported configuration. Invalid normalized inputs return `Err` with a validation message.

## Verification

```sh
cargo fmt --check
cargo clippy --locked --offline --all-targets -- -D warnings
cargo test --locked --offline
```

Run `npm run test:parity` from the project root to compare the native implementation with the archived Python reference on synthetic inputs and public example chains. The analytics comparison checks every output key and list element with a relative numeric tolerance of `1e-12`.
