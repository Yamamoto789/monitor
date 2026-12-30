//! Compares every output key with the Python engine on synthetic and example chains.
use monitor_analytics::{analyze_at, dte_scenarios};
use serde_json::Value;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::{collections::HashMap, path::Path, process::Command, thread};

const SHARDS: usize = 6;

static LEAVES: AtomicUsize = AtomicUsize::new(0);

fn differences(path: &str, actual: &Value, expected: &Value, out: &mut Vec<String>) {
    if !expected.is_object() && !expected.is_array() {
        LEAVES.fetch_add(1, Ordering::Relaxed);
    }
    match (actual, expected) {
        (Value::Object(a), Value::Object(e)) => {
            for (key, value) in e {
                match a.get(key) {
                    Some(found) => differences(&format!("{path}.{key}"), found, value, out),
                    None => out.push(format!("{path}.{key}: missing, expected {value}")),
                }
            }
            for (key, value) in a.iter().filter(|(k, _)| !e.contains_key(*k)) {
                out.push(format!("{path}.{key}: unexpected {value}"));
            }
        }
        (Value::Array(a), Value::Array(e)) => {
            if a.len() != e.len() {
                out.push(format!("{path}: {} items, expected {}", a.len(), e.len()));
            }
            for (i, (found, value)) in a.iter().zip(e).enumerate() {
                differences(&format!("{path}[{i}]"), found, value, out);
            }
        }
        (Value::Number(a), Value::Number(e)) => {
            let (a, e) = (a.as_f64().unwrap(), e.as_f64().unwrap());
            if (a - e).abs() > 1e-12 * a.abs().max(e.abs()) {
                out.push(format!("{path}: {a:?}, expected {e:?}"));
            }
        }
        _ if actual == expected => {}
        _ => out.push(format!("{path}: {actual}, expected {expected}")),
    }
}

fn check(root: &Path, line: &str) -> Vec<String> {
    let case: Value = serde_json::from_str(line).unwrap();
    let name = case["name"].as_str().unwrap();
    let query: HashMap<String, String> = serde_json::from_value(case["query"].clone()).unwrap();
    let clock = case["evaluated"]
        .as_str()
        .map(|t| chrono::DateTime::parse_from_rfc3339(t).unwrap().to_utc());
    let mut out = Vec::new();
    match (
        analyze_at(root, &case["normalized"], &query, clock),
        &case["error"],
    ) {
        (Ok(Some(report)), Value::Null) => {
            differences("", &report, &case["expected"], &mut out);
            if let Some(hours) = case["hours"].as_array() {
                let hours: Vec<f64> = hours.iter().filter_map(Value::as_f64).collect();
                let scenarios = dte_scenarios(root, &report, &hours, None).unwrap();
                differences(".scenarios", &scenarios, &case["scenarios"], &mut out);
            }
        }
        (Err(error), Value::String(expected)) => {
            if case["kind"] == "ValueError" && error != *expected {
                out.push(format!("error {error:?}, expected {expected:?}"));
            }
        }
        (Ok(Some(_)), error) => out.push(format!("succeeded, expected {error}")),
        (Ok(None), _) => out.push("fell back to the provider path".into()),
        (Err(error), _) => out.push(format!("failed: {error}")),
    }
    let total = out.len();
    out.truncate(12);
    if total > 12 {
        out.push(format!("… {total} differences"));
    }
    out.iter().map(|d| format!("{name}: {d}")).collect()
}

#[test]
#[ignore = "requires python3 and the original Python tree"]
fn matches_the_python_engine() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/reference.py");
    let results: Vec<(usize, Vec<String>)> = thread::scope(|scope| {
        let workers: Vec<_> = (0..SHARDS)
            .map(|shard| {
                let (root, script) = (&root, &script);
                scope.spawn(move || {
                    let python = std::env::var("PYTHON").unwrap_or("python3".into());
                    let output = Command::new(python)
                        .arg("-B")
                        .arg(script)
                        .arg(root)
                        .args([shard.to_string(), SHARDS.to_string()])
                        .env("PYTHONIOENCODING", "utf-8")
                        .output()
                        .unwrap();
                    let log = String::from_utf8_lossy(&output.stderr);
                    assert!(output.status.success(), "{log}");
                    let text = String::from_utf8(output.stdout).unwrap();
                    let failures = text.lines().flat_map(|l| check(root, l)).collect();
                    (text.lines().count(), failures)
                })
            })
            .collect();
        workers.into_iter().map(|w| w.join().unwrap()).collect()
    });
    let cases: usize = results.iter().map(|r| r.0).sum();
    let failures: Vec<String> = results.into_iter().flat_map(|r| r.1).collect();
    let leaves = LEAVES.load(Ordering::Relaxed);
    println!(
        "{cases} cases, {leaves} values compared, {} differences",
        failures.len()
    );
    assert!(cases >= 193, "only {cases} cases ran");
    assert!(failures.is_empty(), "{}", failures.join("\n"));
}
