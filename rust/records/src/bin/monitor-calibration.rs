use chrono::Utc;
use monitor_records::collection::{self, Mode};
use serde_json::Value;
use std::{
    env,
    io::Read,
    path::{Path, PathBuf},
    process::{Command, ExitCode, Stdio},
    thread,
    time::{Duration, Instant},
};

const USAGE: &str = "monitor-calibration [--root PROJECT] [--list | --once | --loop [SECONDS] | record [SYMBOL] | settle [SYMBOL]]
Record and settle process only jobs due in the configured exchange timezone.
Set MONITOR_BIN to select a macro-monitor executable. The default is its sibling.";
type Result<T> = std::result::Result<T, String>;

fn executable(root: &Path) -> Result<PathBuf> {
    if let Some(path) = env::var_os("MONITOR_BIN").filter(|s| !s.is_empty()) {
        return PathBuf::from(path)
            .canonicalize()
            .map_err(|_| "Invalid MONITOR_BIN".into());
    }
    let current = env::current_exe().map_err(|e| e.to_string())?;
    let sibling = current.with_file_name(format!("macro-monitor{}", env::consts::EXE_SUFFIX));
    if sibling.is_file() {
        return Ok(sibling);
    }
    let profile = if cfg!(debug_assertions) {
        "debug"
    } else {
        "release"
    };
    let path = root
        .join("rust/monitor/target")
        .join(profile)
        .join(format!("macro-monitor{}", env::consts::EXE_SUFFIX));
    if !path.is_file() {
        return Err("Build macro-monitor or set MONITOR_BIN".into());
    }
    Ok(path)
}

fn snapshot(root: &Path, request: &Value) -> Result<Value> {
    let mut child = Command::new(executable(root)?)
        .arg("snapshot")
        .current_dir(root)
        .env("MONITOR_ROOT", root)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|e| e.to_string())?;
    let sent = serde_json::to_writer(child.stdin.take().unwrap(), request);
    const LIMIT: u64 = 128 * 1024 * 1024;
    let stdout = child.stdout.take().unwrap();
    let reader = thread::spawn(move || {
        let mut data = Vec::new();
        stdout.take(LIMIT + 1).read_to_end(&mut data)?;
        Ok::<_, std::io::Error>(data)
    });
    let start = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if start.elapsed() < Duration::from_secs(300) => {
                thread::sleep(Duration::from_millis(20))
            }
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return Err("Option snapshot timed out or was interrupted".into());
            }
        }
    };
    let data = reader
        .join()
        .map_err(|_| "Snapshot output interrupted")?
        .map_err(|e| e.to_string())?;
    if sent.is_err() || !status.success() || data.len() as u64 > LIMIT {
        return Err("Option snapshot failed or exceeded the size limit".into());
    }
    let result: Value = serde_json::from_slice(&data).map_err(|_| "Invalid snapshot response")?;
    if !result.is_object() {
        return Err("Option snapshot not supported by native provider".into());
    }
    Ok(result)
}

fn run() -> Result<bool> {
    let args: Vec<_> = env::args().skip(1).collect();
    let parts: Vec<_> = args.iter().map(String::as_str).collect();
    let (root, parts) = match parts.as_slice() {
        ["--root", dir, rest @ ..] => (PathBuf::from(dir), rest),
        rest => (
            env::var_os("MONITOR_ROOT")
                .map(PathBuf::from)
                .unwrap_or_else(|| PathBuf::from(".")),
            rest,
        ),
    };
    let (mode, interval) = match parts {
        [] | ["--once"] => (Mode::Once, None),
        ["--list"] => (Mode::List, None),
        ["record"] | ["record", _] => (Mode::Record(parts.get(1).copied()), None),
        ["settle"] | ["settle", _] => (Mode::Settle(parts.get(1).copied()), None),
        ["--loop"] => (Mode::Once, Some(600)),
        ["--loop", seconds] => (
            Mode::Once,
            Some(
                seconds
                    .parse::<u64>()
                    .ok()
                    .filter(|n| *n > 0)
                    .ok_or("Expected positive interval")?,
            ),
        ),
        ["--help" | "-h"] => {
            println!("{USAGE}");
            return Ok(true);
        }
        _ => return Err(USAGE.into()),
    };
    let root = root.canonicalize().map_err(|e| e.to_string())?;
    loop {
        let report = collection::run(&root, Utc::now(), mode, |req| snapshot(&root, req))?;
        println!("{report}");
        let Some(seconds) = interval else {
            return Ok(report["failed"].as_array().is_none_or(Vec::is_empty));
        };
        thread::sleep(Duration::from_secs(seconds));
    }
}
fn main() -> ExitCode {
    match run() {
        Ok(true) => ExitCode::SUCCESS,
        Ok(false) => ExitCode::FAILURE,
        Err(e) => {
            eprintln!("{e}");
            ExitCode::FAILURE
        }
    }
}
