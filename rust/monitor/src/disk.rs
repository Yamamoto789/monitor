//! Best-effort persistent option caches. A failed read is a cache miss, and
//! unavailable storage never prevents a fresh analysis from being returned.
use crate::Query;
use chrono::{DateTime, SecondsFormat, Utc};
use chrono_tz::America::New_York;
use monitor_collector::calendar::Calendar;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    io::{self, BufReader, BufWriter, Write},
    path::{Path, PathBuf},
    time::{Duration, SystemTime},
};

const CACHE: &str = "_api_cache";
const ARCHIVE: &str = "_latest_intraday";
const MAX_BYTES: u64 = 128 * 1024 * 1024;

fn field<'a>(q: &'a Query, name: &str, default: &'a str) -> &'a str {
    q.get(name)
        .map(String::as_str)
        .filter(|v| !v.is_empty())
        .unwrap_or(default)
}

// Match query_dte_scope and json.dumps(sort_keys=True, separators=(",", ":")).
// Omitted and explicitly empty bounds are distinct when the other bound is supplied.
fn scope(q: &Query) -> Option<String> {
    let supplied = |keys: &[&str]| {
        keys.iter()
            .filter_map(|k| q.get(*k).filter(|v| !v.is_empty()))
            .collect::<Vec<_>>()
    };
    let exact = supplied(&["expiration", "exact_expiry", "exact_expiration"]);
    let bucket = supplied(&["dte_bucket", "dte"]);
    let range = !supplied(&["min_dte", "max_dte"]).is_empty();
    let data = match (exact.as_slice(), bucket.as_slice(), range) {
        ([], [], false) => return Some("all".into()),
        ([expiry], [], false) => json!({"expiration":expiry}),
        ([], [label], false) => json!({"bucket":label}),
        ([], [], true) => json!({"max_dte":q.get("max_dte"),"min_dte":q.get("min_dte")}),
        _ => return None,
    };
    let mut canonical = String::new();
    for c in data.to_string().encode_utf16() {
        if c < 127 {
            canonical.push(c as u8 as char)
        } else {
            canonical.push_str(&format!("\\u{c:04x}"))
        }
    }
    Some(format!("{:x}", Sha256::digest(canonical.as_bytes()))[..16].to_owned())
}

fn filename(parts: &[&str]) -> Option<String> {
    let mut out = String::new();
    let mut replaced = false;
    for c in parts.join("__").chars() {
        if c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-') {
            out.push(c);
            replaced = false;
        } else {
            if !replaced {
                out.push('_');
            }
            replaced = true;
        }
    }
    out.push_str(".json");
    (out.len() <= 255).then_some(out)
}

fn key(q: &Query) -> Option<String> {
    let source = q.get("source")?;
    let symbol = q.get("symbol")?;
    if matches!(source.as_str(), "" | "demo" | "cboe") || symbol.is_empty() {
        return None;
    }
    filename(&[
        source,
        &symbol.to_ascii_uppercase(),
        field(q, "dealer_model", "default"),
        field(q, "trade_provider", "no-trade-provider"),
        &scope(q)?,
    ])
}

// Inspect each managed directory separately. Never create a directory on a read
// or traverse a pre-existing link into a different project or user directory.
fn directory(root: &Path, kind: &str, create: bool) -> io::Result<PathBuf> {
    let mut dir = root.to_path_buf();
    if !dir.symlink_metadata()?.is_dir() {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    for child in ["snapshots", kind] {
        dir.push(child);
        if create
            && let Err(e) = fs::create_dir(&dir)
            && e.kind() != io::ErrorKind::AlreadyExists
        {
            return Err(e);
        }
        if !dir.symlink_metadata()?.is_dir() {
            return Err(io::ErrorKind::InvalidInput.into());
        }
    }
    Ok(dir)
}

fn read(root: &Path, kind: &str, name: &str, ttl: Option<u64>) -> io::Result<Value> {
    let path = directory(root, kind, false)?.join(name);
    let metadata = path.symlink_metadata()?;
    if !metadata.is_file() || metadata.len() > MAX_BYTES {
        return Err(io::ErrorKind::InvalidData.into());
    }
    let file = File::open(&path)?;
    let opened = file.metadata()?;
    if !opened.is_file() || opened.len() > MAX_BYTES {
        return Err(io::ErrorKind::InvalidData.into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if metadata.dev() != opened.dev() || metadata.ino() != opened.ino() || opened.nlink() != 1 {
            return Err(io::ErrorKind::InvalidData.into());
        }
    }
    if let Some(ttl) = ttl {
        let age = SystemTime::now()
            .duration_since(opened.modified()?)
            .map_err(|_| io::ErrorKind::InvalidData)?;
        if age >= Duration::from_secs(ttl) {
            return Err(io::ErrorKind::InvalidData.into());
        }
    }
    let payload: Value = serde_json::from_reader(BufReader::new(file))?;
    if !payload.is_object() {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(payload)
}

fn write(root: &Path, kind: &str, name: &str, data: &Value) -> io::Result<()> {
    let dir = directory(root, kind, true)?;
    let path = dir.join(name);
    match path.symlink_metadata() {
        Ok(meta) if !meta.is_file() => return Err(io::ErrorKind::InvalidInput.into()),
        Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e),
        _ => {}
    }
    let mut temp = tempfile::NamedTempFile::new_in(dir)?;
    {
        let mut writer = BufWriter::new(temp.as_file_mut());
        serde_json::to_writer(&mut writer, data)?;
        writer.write_all(b"\n")?;
        writer.flush()?;
    }
    if temp.as_file().metadata()?.len() > MAX_BYTES {
        return Err(io::ErrorKind::InvalidData.into());
    }
    temp.persist(path).map_err(|e| e.error)?;
    Ok(())
}

pub fn load(root: &Path, q: &Query, ttl: u64) -> Option<Value> {
    if ttl == 0 {
        return None;
    }
    let report = read(root, CACHE, &key(q)?, Some(ttl)).ok()?;
    if q.get("source").is_some_and(|v| v == "marketdata") {
        if report["symbol"] != *q.get("symbol")? || report["provenance"]["source"] != "marketdata" {
            return None;
        }
        let stamp = DateTime::parse_from_rfc3339(report["timestamp"].as_str()?).ok()?;
        let now = Utc::now();
        if stamp > now
            || stamp.with_timezone(&New_York).date_naive()
                < Calendar::load(root).ok()?.completed(now).ok()?
        {
            return None;
        }
    }
    Some(report)
}

fn populated(v: &Value) -> bool {
    match v {
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
        _ => false,
    }
}

fn valid(outlook: &Value) -> bool {
    outlook["status"] == "available"
        && outlook["session"]["state"] == "open"
        && populated(&outlook["cone"])
        && populated(&outlook["terminal_distribution"])
}

fn archive(root: &Path, q: &Query, report: &mut Value) {
    let Some(symbol) = report["symbol"].as_str().filter(|s| !s.is_empty()) else {
        return;
    };
    let source = field(q, "source", "");
    let model = field(q, "dealer_model", "default");
    let Some(name) = filename(&[source, &symbol.to_ascii_uppercase(), model]) else {
        return;
    };
    let outlook = &report["intraday_outlook"];
    if !outlook.is_object() {
        return;
    }
    if outlook["status"] == "available" {
        if valid(outlook) {
            let payload = json!({"schema_version":"intraday-archive/1.0","symbol":symbol,
                "instrument_id":report["instrument_id"],"source":source,"dealer_model":model,
                "saved_at":Utc::now().to_rfc3339_opts(SecondsFormat::Secs,true),
                "report_timestamp":report["timestamp"],"underlying_price":report["underlying_price"],
                "data_quality_status":report["data_quality"]["status"],"outlook":outlook});
            let _ = write(root, ARCHIVE, &name, &payload);
        }
        return;
    }
    let historical = match read(root, ARCHIVE, &name, None) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => json!({"status":"not_saved",
            "message":"尚未保存此標的的開盤期間有效模型；下一次開盤時計算成功後會自動保留。"}),
        Err(_) => json!({"status":"unavailable","message":"最近有效模型存檔無法讀取。"}),
        Ok(mut saved)
            if saved["symbol"] == symbol
                && saved["source"] == source
                && saved["dealer_model"] == model
                && saved["schema_version"] == "intraday-archive/1.0"
                && valid(&saved["outlook"]) =>
        {
            saved["status"] = json!("available");
            saved["is_historical"] = json!(true);
            saved["warning"] =
                json!("這是最近一次開盤期間保存的模型，不是目前休市狀態或下一交易日的即時預測。");
            saved
        }
        Ok(_) => {
            json!({"status":"unavailable","message":"最近模型存檔不是可用的開盤期間概率輸出。"})
        }
    };
    report["intraday_outlook"]["historical_model"] = historical;
}

pub fn store(root: &Path, q: &Query, ttl: u64, report: &mut Value) {
    if matches!(field(q, "source", ""), "" | "demo") || !report.is_object() {
        return;
    }
    // The intraday archive spans structural expiry scopes and trade providers.
    // Cboe's local file can change at any time, so only its archive is retained.
    archive(root, q, report);
    if ttl > 0
        && let Some(name) = key(q)
    {
        let _ = write(root, CACHE, &name, report);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn query(source: &str) -> Query {
        Query::from([
            ("source".into(), source.into()),
            ("symbol".into(), "SPX".into()),
        ])
    }

    fn open_report() -> Value {
        json!({"symbol":"SPX","timestamp":"2026-06-11T15:00:00Z","instrument_id":"TEST","underlying_price":90.,
            "data_quality":{"status":"OK"},"intraday_outlook":{"status":"available","session":{"state":"open"},
            "cone":[{"lower":88,"upper":93}],"terminal_distribution":{"midpoint":91}}})
    }

    fn closed_report() -> Value {
        json!({"symbol":"SPX","intraday_outlook":{"status":"unavailable","session":{"state":"closed"}}})
    }

    #[test]
    fn cache_keys_match_python_including_aliases_and_missing_bounds() {
        for (keys, expected) in [
            (vec![], "all"),
            (vec![("dte", "0")], "26d7a1d897ac111d"),
            (vec![("dte_bucket", "1-7")], "b813caa3ad9f1c7f"),
            (vec![("expiration", "2027-01-15")], "760f02bf535f731b"),
            (vec![("exact_expiry", "2027-01-15")], "760f02bf535f731b"),
            (vec![("exact_expiration", "2027-01-15")], "760f02bf535f731b"),
            (vec![("min_dte", "1")], "31d7199fa7c4c975"),
            (vec![("max_dte", "10")], "cbefc52a7a86a141"),
            (
                vec![("min_dte", "1"), ("max_dte", "10")],
                "8ea747ed436f49ef",
            ),
            (vec![("min_dte", ""), ("max_dte", "10")], "df1211b7ca4e8245"),
        ] {
            let mut q = query("marketdata");
            for (k, v) in keys {
                q.insert(k.into(), v.into());
            }
            assert_eq!(
                key(&q).unwrap(),
                format!("marketdata__SPX__default__no-trade-provider__{expected}.json")
            );
        }
        let mut q = query("marketdata");
        q.insert("expiration".into(), "2027-01-15".into());
        q.insert("dte".into(), "1-7".into());
        assert!(key(&q).is_none());
        assert_eq!(
            filename(&["cboe", "^SPX", "one / two"]).unwrap(),
            "cboe___SPX__one_two.json"
        );
    }

    #[test]
    fn misses_are_read_only_and_restarts_respect_ttl_and_scopes() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        let q = query("ibkr");
        assert!(load(root, &q, 60).is_none());
        assert!(!root.join("snapshots").exists());
        let mut report = json!({"symbol":"SPX","value":1});
        store(root, &q, 0, &mut report);
        assert!(!root.join("snapshots").exists());
        store(root, &q, 60, &mut report);
        assert_eq!(load(root, &q, 60), Some(report.clone()));
        for (k, v) in [
            ("dealer_model", "unsigned"),
            ("trade_provider", "other"),
            ("dte", "0"),
            ("source", "hkex"),
        ] {
            let mut other = q.clone();
            other.insert(k.into(), v.into());
            assert!(load(root, &other, 60).is_none());
        }
        let path = directory(root, CACHE, false)
            .unwrap()
            .join(key(&q).unwrap());
        let file = File::options().write(true).open(&path).unwrap();
        file.set_modified(SystemTime::now() - Duration::from_secs(60))
            .unwrap();
        assert!(load(root, &q, 60).is_none());
        file.set_modified(SystemTime::now() + Duration::from_secs(60))
            .unwrap();
        assert!(load(root, &q, 60).is_none());
        fs::write(&path, "[]").unwrap();
        assert!(load(root, &q, 60).is_none());
        fs::write(&path, "{").unwrap();
        assert!(load(root, &q, 60).is_none());
        store(root, &q, 60, &mut report);
        assert_eq!(load(root, &q, 60), Some(report));
    }

    #[test]
    fn marketdata_requires_recent_matching_quote_even_in_fresh_file() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        fs::create_dir(root.join("config")).unwrap();
        fs::write(
            root.join("config/market_holidays.json"),
            r#"{"US_EQUITY":{}}"#,
        )
        .unwrap();
        let q = query("marketdata");
        let mut report = json!({"symbol":"SPX","timestamp":Utc::now().to_rfc3339(),"provenance":{"source":"marketdata"}});
        store(root, &q, 900, &mut report);
        assert_eq!(load(root, &q, 900), Some(report.clone()));
        for (field, value) in [
            ("symbol", json!("SPY")),
            ("provenance", json!({"source":"ibkr"})),
            ("timestamp", json!("2001-01-01T20:00:00Z")),
            ("timestamp", json!("2200-01-01T16:00:00")),
            ("timestamp", json!("2200-01-01T20:00:00Z")),
        ] {
            let mut bad = report.clone();
            bad[field] = value;
            store(root, &q, 900, &mut bad);
            assert!(load(root, &q, 900).is_none());
        }
    }

    #[test]
    fn demo_skips_storage_and_cboe_only_archives_complete_open_models() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        let mut report = open_report();
        store(root, &query("demo"), 60, &mut report);
        assert!(!root.join("snapshots").exists());
        let mut q = query("cboe");
        let mut closed = closed_report();
        store(root, &q, 60, &mut closed);
        assert_eq!(
            closed["intraday_outlook"]["historical_model"]["status"],
            "not_saved"
        );
        store(root, &q, 60, &mut report);
        assert!(load(root, &q, 60).is_none());
        assert!(!root.join("snapshots/_api_cache").exists());
        let mut incomplete = open_report();
        incomplete["underlying_price"] = json!(500.);
        incomplete["intraday_outlook"]["cone"] = json!([]);
        store(root, &q, 60, &mut incomplete);
        q.insert("dte".into(), "0".into());
        q.insert("trade_provider".into(), "synthetic".into());
        store(root, &q, 60, &mut closed);
        let outlook = &closed["intraday_outlook"];
        assert_eq!(outlook["session"]["state"], "closed");
        assert_eq!(outlook["status"], "unavailable");
        let archived = &outlook["historical_model"];
        assert_eq!(archived["status"], "available");
        assert_eq!(archived["is_historical"], true);
        assert_eq!(archived["outlook"], report["intraday_outlook"]);
        assert_eq!(archived["underlying_price"], 90.);
        assert_eq!(archived["data_quality_status"], "OK");
        q.insert("dealer_model".into(), "another".into());
        store(root, &q, 60, &mut closed);
        assert_eq!(
            closed["intraday_outlook"]["historical_model"]["status"],
            "not_saved"
        );
    }

    #[test]
    fn malformed_and_wrong_archive_never_replace_current_status() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        let q = query("ibkr");
        let dir = directory(root, ARCHIVE, true).unwrap();
        for text in ["{", r#"{"outlook":{"status":"available"},"symbol":"SPY"}"#] {
            fs::write(dir.join("ibkr__SPX__default.json"), text).unwrap();
            let mut report = closed_report();
            store(root, &q, 30, &mut report);
            assert_eq!(
                report["intraday_outlook"]["historical_model"]["status"],
                "unavailable"
            );
            assert_eq!(load(root, &q, 30), Some(report));
        }
    }

    #[cfg(unix)]
    #[test]
    fn cache_refuses_symlinked_directories_and_entries() {
        use std::os::unix::fs::symlink;
        let temp = tempfile::tempdir().unwrap();
        let outside = tempfile::tempdir().unwrap();
        let root = temp.path();
        let q = query("ibkr");
        symlink(outside.path(), root.join("snapshots")).unwrap();
        store(root, &q, 60, &mut open_report());
        assert!(load(root, &q, 60).is_none());
        assert_eq!(fs::read_dir(outside.path()).unwrap().count(), 0);
        fs::remove_file(root.join("snapshots")).unwrap();
        let dir = directory(root, CACHE, true).unwrap();
        let file = outside.path().join("sentinel");
        fs::write(&file, "{}").unwrap();
        let link = dir.join(key(&q).unwrap());
        symlink(&file, &link).unwrap();
        assert!(load(root, &q, 60).is_none());
        store(root, &q, 60, &mut open_report());
        assert!(link.is_symlink());
        assert_eq!(fs::read_to_string(&file).unwrap(), "{}");
    }
}
