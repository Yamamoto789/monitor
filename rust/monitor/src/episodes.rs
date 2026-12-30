//! Explicit CLI-only archives. The public HTTP router accepts no file names.
use anyhow::{Context, Result, bail, ensure};
use monitor_analytics::py::{dumps, sha256_hex};
use monitor_collector::{
    calendar::{Stamp, iso, timestamp},
    files::{atomic, lock, read_optional},
};
use serde_json::{Value as V, json};
use std::{
    collections::BTreeMap,
    fs::File,
    path::{Path, PathBuf},
};

const VERSION: &str = "pit-versioned-observation-store/1.0";
const EPISODE: &str = "episode_as_of";
const FEATURE: &str = "feature_as_of";
fn text<'a>(v: &'a V, key: &str) -> Result<&'a str> {
    v[key]
        .as_str()
        .filter(|s| !s.is_empty())
        .with_context(|| format!("Missing {key}"))
}
fn stamp(v: &V, key: &str) -> Result<Stamp> {
    timestamp(text(v, key)?)
}
fn revision(row: &V) -> u64 {
    row["revision"].as_u64().unwrap_or(0)
}

pub struct Archive<'a> {
    path: &'a Path,
    field: &'static str,
    rows: Vec<V>,
    _guard: Option<File>,
}
impl<'a> Archive<'a> {
    fn open(path: &'a Path, field: &'static str, write: bool) -> Result<Self> {
        ensure!(
            !path.is_symlink() && path.file_name().is_some(),
            "Invalid archive path"
        );
        let mut sidecar = path.as_os_str().to_owned();
        sidecar.push(".lock");
        let guard = if write {
            lock(&PathBuf::from(sidecar), true)?
        } else {
            None
        };
        let data = read_optional(path)?.unwrap_or(json!([]));
        ensure!(
            data["schema_version"].is_null() || data["schema_version"] == VERSION,
            "Unknown archive version"
        );
        let rows = data
            .get("records")
            .unwrap_or(&data)
            .as_array()
            .context("Invalid archive records")?;
        for row in rows {
            text(row, "instrument_id")?;
            stamp(row, field)?;
            stamp(row, "fetched_at")?;
        }
        Ok(Self {
            path,
            field,
            rows: rows.clone(),
            _guard: guard,
        })
    }
    fn visible(&self, id: &str, cutoff: Stamp) -> Result<Vec<V>> {
        let mut selected = BTreeMap::new();
        for r in self.rows.iter().filter(|r| r["instrument_id"] == id) {
            let fetched = stamp(r, "fetched_at")?;
            if fetched > cutoff || stamp(r, self.field)? > cutoff {
                continue;
            }
            if ["available_at", "published_at"]
                .into_iter()
                .filter(|k| !r[*k].is_null())
                .map(|k| stamp(r, k))
                .collect::<Result<Vec<_>>>()?
                .into_iter()
                .any(|d| d > cutoff)
            {
                continue;
            }
            let rank = (fetched, revision(r));
            let key = text(r, self.field)?;
            if selected.get(key).is_none_or(|&(prev, _)| prev < rank) {
                selected.insert(key, (rank, r));
            }
        }
        Ok(selected.into_values().map(|(_, r)| r.clone()).collect())
    }
    fn append(&mut self, mut row: V, fetched: Stamp) -> Result<V> {
        ensure!(self._guard.is_some(), "Read-only archive");
        let obj = row.as_object_mut().context("Expected observation object")?;
        for k in [
            "revision",
            "record_id",
            "supersedes_record_id",
            "fetched_at",
            "payload_hash",
            "storage_schema_version",
            "stored_at",
            "storage_metadata",
        ] {
            obj.remove(k);
        }
        let id = text(&row, "instrument_id")?;
        let instant = text(&row, self.field)?;
        timestamp(instant)?;
        for k in ["available_at", "published_at"] {
            if !row[k].is_null() {
                stamp(&row, k)?;
            }
        }
        let digest = sha256_hex(&dumps(&row, true), 64);
        let last = self
            .rows
            .iter()
            .filter(|r| r["instrument_id"] == id && r[self.field] == instant)
            .max_by_key(|r| revision(r));
        if let Some(prev) = last
            && prev["payload_hash"] == digest
        {
            return Ok(prev.clone());
        }
        let rev = last
            .map_or(0, revision)
            .checked_add(1)
            .context("Too many revisions")?;
        let key = sha256_hex(&format!("{id}|{instant}|{rev}|{digest}"), 64);
        row["record_id"] = json!(key);
        row["revision"] = json!(rev);
        row["payload_hash"] = json!(digest);
        row["fetched_at"] = json!(iso(fetched));
        row["supersedes_record_id"] = last.map_or(V::Null, |r| r["record_id"].clone());
        self.rows.push(row.clone());
        atomic(
            self.path,
            &json!({"schema_version":VERSION,"records":self.rows}),
        )?;
        Ok(row)
    }
    pub fn capture(&mut self, report: &mut V) -> Result<()> {
        let analytics = &report["options_intelligence"];
        let shared = &analytics["shared_snapshot"];
        let observed = stamp(report, "timestamp")?;
        let id = format!("{}:{}", text(report, "market")?, text(report, "symbol")?);
        let fetched = shared["fetched_at"]
            .as_str()
            .or_else(|| analytics["fetched_at"].as_str())
            .unwrap_or(text(report, "timestamp")?);
        let previous = self
            .visible(&id, observed)?
            .into_iter()
            .filter_map(|r| {
                let t = stamp(&r, EPISODE).ok()?;
                (t < observed).then_some((t, r))
            })
            .max_by_key(|(t, _)| *t)
            .map(|(_, r)| r);
        let options = &analytics["forward_options"]["regime"];
        let price = &shared["price_momentum_regime"];
        let changed = previous
            .as_ref()
            .is_none_or(|r| r["options_regime"] != *options);
        let moved = previous
            .as_ref()
            .is_none_or(|r| r["price_momentum_regime"] != *price);
        let date = observed.date_naive().to_string();
        let row=self.append(json!({"schema_version":"options-pit-episode/1.0","instrument_id":id,"episode_as_of":report["timestamp"],"available_at":fetched,
            "symbol":report["symbol"],"market":report["market"],"options_regime":options,"price_momentum_regime":price,
            "options_transition":changed,"price_transition":moved,"options_transition_date":changed.then_some(&date),"price_transition_date":moved.then_some(&date)
        }),timestamp(fetched)?)?;
        report["options_intelligence"]["forward_options"]["episode_store"] =
            json!({"status":"CAPTURED","path":self.path,"record_id":row["record_id"]});
        Ok(())
    }
}

pub fn prepare<'a>(path: &'a str, chain: &mut V) -> Result<Archive<'a>> {
    let archive = Archive::open(Path::new(path), EPISODE, true)?;
    if chain["options_lead_days_history"].is_null() {
        let id = format!("{}:{}", text(chain, "market")?, text(chain, "symbol")?);
        chain["options_lead_days_history"] =
            V::Array(archive.visible(&id, stamp(chain, "timestamp")?)?);
    }
    Ok(archive)
}

pub fn cli(req: &V) -> Result<V> {
    let op = text(req, "operation")?;
    let field = match req["kind"].as_str() {
        Some("episode") => EPISODE,
        Some("feature") => FEATURE,
        _ => bail!("Expected feature or episode"),
    };
    let mut a = Archive::open(Path::new(text(req, "path")?), field, op != "query")?;
    match op {
        "query" => Ok(V::Array(
            a.visible(text(req, "instrument_id")?, stamp(req, "cutoff")?)?,
        )),
        "append" => {
            let row = &req["record"];
            let fetched = req["fetched_at"]
                .as_str()
                .or_else(|| row["available_at"].as_str())
                .unwrap_or(text(row, field)?);
            a.append(row.clone(), timestamp(fetched)?)
        }
        "outcome" if field == FEATURE => {
            let cutoff = stamp(req, "cutoff")?;
            let outcome = &req["outcome"];
            if outcome["available_at"].is_null() || stamp(outcome, "available_at")? > cutoff {
                return Ok(V::Null);
            }
            let Some(mut r) = a
                .visible(text(req, "instrument_id")?, cutoff)?
                .into_iter()
                .find(|r| r[FEATURE] == req[FEATURE])
            else {
                return Ok(V::Null);
            };
            r["outcome"] = outcome.clone();
            r["outcome_available_at"] = outcome["available_at"].clone();
            a.append(r, cutoff)
        }
        _ => bail!("Unknown archive operation"),
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn revisions_and_publication_cutoffs() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("episodes.json");
        let mut archive = Archive::open(&path, EPISODE, true)?;
        let t = |day| timestamp(&format!("2026-04-0{day}T00:00:00Z"));
        let observation = |v| json!({"instrument_id":"M:X","episode_as_of":iso(t(1).unwrap()),"published_at":iso(t(2).unwrap()),"x":v});
        let first = archive.append(observation(1), t(1)?)?;
        assert_eq!(first, archive.append(observation(1), t(2)?)?);
        let second = archive.append(observation(2), t(3)?)?;
        let third = archive.append(observation(1), t(4)?)?;
        assert_eq!(third["revision"], 3);
        assert_eq!(third["supersedes_record_id"], second["record_id"]);
        assert!(archive.visible("M:X", t(1)?)?.is_empty());
        assert_eq!(archive.visible("M:X", t(2)?)?, [first]);
        assert_eq!(archive.visible("M:X", t(3)?)?, [second]);
        assert_eq!(archive.visible("M:X", t(4)?)?, [third]);
        assert!(
            archive
                .append(
                    json!({"instrument_id":"X","episode_as_of":"2026-02-02"}),
                    t(2)?
                )
                .is_err()
        );
        Ok(())
    }
    #[test]
    fn cannot_attach_unknown_outcomes() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("features.json");
        let mut req = json!({"path":path,"kind":"feature","operation":"append","instrument_id":"M:X","feature_as_of":"2026-05-01T00:00:00Z","cutoff":"2026-05-02T00:00:00Z","outcome":{"available_at":"2026-05-03T00:00:00Z","value":1}});
        req["record"] = json!({"instrument_id":"M:X","feature_as_of":req[FEATURE],"price":10});
        cli(&req)?;
        req["operation"] = json!("outcome");
        assert!(cli(&req)?.is_null());
        req["cutoff"] = json!("2026-05-03T00:00:00Z");
        assert_eq!(cli(&req)?["revision"], 2);
        req["operation"] = json!("query");
        req["cutoff"] = json!("2026-05-02T00:00:00Z");
        assert!(cli(&req)?[0]["outcome"].is_null());
        Ok(())
    }
}
