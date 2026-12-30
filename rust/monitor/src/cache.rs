//! LRU with per-key in-flight deduplication. No lock is held during retrieval.
use serde_json::Value;
use std::{
    collections::VecDeque,
    future::Future,
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};
use tokio::sync::OnceCell;

type Outcome = Result<Value, String>;
struct Entry {
    key: String,
    result: OnceCell<(Instant, Outcome)>,
}
#[derive(Default)]
pub struct Cache(Mutex<VecDeque<Arc<Entry>>>);
impl Cache {
    pub fn len(&self) -> usize {
        self.0
            .lock()
            .unwrap()
            .iter()
            .filter(|e| {
                e.result
                    .get()
                    .is_some_and(|(end, r)| *end > Instant::now() && r.is_ok())
            })
            .count()
    }
    pub async fn get<F: Future<Output = Outcome>>(
        &self,
        key: String,
        seconds: u64,
        refresh: bool,
        load: impl FnOnce() -> F,
    ) -> Outcome {
        let entry = {
            let mut entries = self.0.lock().unwrap();
            let prior = entries
                .iter()
                .position(|e| e.key == key)
                .and_then(|n| entries.remove(n));
            let entry = prior
                .filter(|e| {
                    e.result
                        .get()
                        .is_none_or(|(end, _)| !refresh && *end > Instant::now())
                })
                .unwrap_or_else(|| {
                    Arc::new(Entry {
                        key,
                        result: OnceCell::new(),
                    })
                });
            if entries.len() >= 64 {
                if let Some(index) = entries
                    .iter()
                    .position(|e| e.result.get().is_some() || Arc::strong_count(e) == 1)
                {
                    entries.remove(index);
                } else {
                    return Err("Too many pending requests".into());
                }
            }
            entries.push_back(entry.clone());
            entry
        };
        entry
            .result
            .get_or_init(|| async {
                let result = load().await;
                let ttl = match &result {
                    Err(_) => 0,
                    Ok(v)
                        if matches!(
                            v["status"].as_str(),
                            Some("UNAVAILABLE" | "DEGRADED_STALE_FALLBACK")
                        ) =>
                    {
                        seconds.min(30)
                    }
                    _ => seconds,
                };
                (Instant::now() + Duration::from_secs(ttl), result)
            })
            .await
            .1
            .clone()
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    #[tokio::test]
    async fn coalesces_and_recovers_after_errors() {
        let c = Cache::default();
        let calls = AtomicUsize::new(0);
        let run = || {
            c.get("a".into(), 30, false, || async {
                tokio::task::yield_now().await;
                Ok(Value::from(calls.fetch_add(1, Ordering::SeqCst)))
            })
        };
        let (a, b) = tokio::join!(run(), run());
        assert_eq!(a, b);
        assert_eq!(calls.load(Ordering::SeqCst), 1);
        assert!(
            c.get("a".into(), 30, true, || async { Err("outage".into()) })
                .await
                .is_err()
        );
        assert_eq!(run().await.unwrap(), 1);
        assert_eq!(c.len(), 1);
    }
}
