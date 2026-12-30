# monitor-leverage

Native LETF history, calculation, issuer updates and v1 API projections.
The offline entry points below only read existing inputs. The service calls
`load_live(root, as_of)` to refresh due data for current queries. Historical
queries stay offline. The collector calls `collect_live(root, if_stale)`
to fetch observations and update the local stores. Neither starts Python.

## Integration

```rust
use monitor_leverage::{handle, project};
use serde_json::Value;
use std::{collections::HashMap, path::Path};

fn example(root: &Path, dataset: &Value) -> Result<(), String> {
    let path = "/api/v1/leverage/single-stock-etf/series";
    let query = HashMap::from([
        ("underlying".into(), "AAA".into()),
        ("as_of".into(), "2025-03-31".into()),
        ("since".into(), "2025-02-01".into()),
    ]);
    let from_files = handle(root, path, &query)?;
    let from_memory = project(path, &query, dataset)?;
    assert!(from_memory.is_some());
    let _ = from_files;
    Ok(())
}
```

- Pass the **monitor root** containing `config/` and `runtime/`. The two
  observation files and the provider health file use the existing names.
  A nonempty `LEVERAGED_ETF_CSV` replaces both stores. Relative CSV paths are
  relative to the server working directory, as in the Python process.
- `Ok(Some(value))` includes legitimate `UNAVAILABLE` results. Return the
  `agent.md` string as raw UTF-8 Markdown. Other routes return JSON.
- `Ok(None)` means the path is unknown or the caller must use its existing
  live acquisition path. This includes a due issuer refresh and a missing
  latest return, daily volatility or ADV requiring live market data.
  Keep the existing refresh, capture, cache and failed-refresh handling there.
- `Err(message)` reports invalid inputs, including missing required parameters.
  `project` does no file or network I/O and always recognizes all ten v1 paths.
- `load_leverage_history`, `dataset_from_history` and `load_leverage_dataset`
  separate acquisition from computation. `calculate_dataset(root, rows, options)`
  accepts the Python model's option names as a JSON object, including
  `episode_config`, `underlying_returns`, `known_products`, `cross_strategy`,
  `scenarios`, and `as_of`. The raw model uses its published defaults, while
  the history path reads the configured episode parameters.
  `dataset_from_rows` returns the in-memory provider envelope. `detect_episode`,
  `percentile` and `methodology` are also available independently.
- `leveraged_etf_view` projects a dataset onto one underlying.
  `market_context` computes and joins context from caller-supplied price bars.
- Static documents, the published formulae, defaults and report field lists
  under `assets/` mirror the reference model. Refresh those assets when the
  public contract changes. They contain no observation data.

## Offline verification

From this directory, using the project's Rust toolchain and cached dependencies,
run the following commands. Run `npm run test:parity` at project root with Python 3.10 or later to compare synthetic fixtures in a temporary directory.

```sh
cargo fmt --check
cargo --offline clippy --all-targets -- -D warnings
cargo --offline test
cargo --offline build --example offline
```

The differential suite checks whole JSON values, including every session's
input snapshot hash, event IDs, stale carry-forward, availability timestamps,
split factors across gaps, revision selection, coverage, pressure percentiles,
summary rankings, errors and Markdown. CSV diagnostic success timestamps are
checked for UTC format. The future cutoff is checked against the test clock.
No live provider accuracy, network timing or capture writes are tested.

The optional example reads a single JSON request on stdin. Supply a fixture
directory explicitly. This example needs no config files.

```sh
printf '%s' '{"path":"/api/v1/leverage/agent.json"}' | cargo --offline run --quiet --example offline -- .
```
