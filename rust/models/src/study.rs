//! Forward windows are complete only. Training excludes the current anchor and all its future outcomes.
use super::{stats::*, *};
use chrono::{DateTime, Datelike};
use std::collections::BTreeSet;

pub const HORIZONS: [usize; 4] = [1, 5, 10, 20];
const MIN_TRAIN: usize = 504;
const TARGET: usize = 5;
const STEP: usize = 63;
const PENALTY: f64 = 0.02;
const FREEZE: &str = "2026-01-01";

#[derive(Deserialize)]
pub struct Day {
    pub day: Date,
    pub close: f64,
    pub score: f64,
    #[serde(default)]
    pub factors: BTreeMap<String, f64>,
}
pub fn history(v: &V) -> Result<Vec<Day>> {
    let h: Vec<Day> = parse(v)?;
    if h.windows(2).any(|p| p[0].day >= p[1].day)
        || h.iter()
            .any(|r| r.close <= 0. || !(0.0..=100.).contains(&r.score))
    {
        return Err("Invalid study series".into());
    }
    Ok(h)
}
#[derive(Clone, Copy, Default)]
pub struct Outcome {
    ret: f64,
    loss: f64,
    vol: f64,
}
pub fn outcome(p: &[f64]) -> Outcome {
    let mut peak = p[0];
    let mut loss = 0f64;
    let mut variance = 0.;
    for pair in p.windows(2) {
        peak = peak.max(pair[1]);
        loss = loss.max(1. - pair[1] / peak);
        variance += (pair[1] / pair[0]).ln().powi(2);
    }
    Outcome {
        ret: 100. * (p[p.len() - 1] / p[0] - 1.),
        loss: 100. * loss,
        vol: 100. * (252. * variance / (p.len() - 1) as f64).sqrt(),
    }
}
fn correlation(a: &[f64], b: &[f64]) -> Option<f64> {
    if a.len() < 2 || a.iter().all(|x| *x == a[0]) || b.iter().all(|x| *x == b[0]) {
        return None;
    }
    let x = mean(a);
    let y = mean(b);
    let cov = sum(a.iter().zip(b).map(|(u, v)| (u - x) * (v - y)));
    let xx = sum(a.iter().map(|u| (u - x) * (u - x)));
    let yy = sum(b.iter().map(|v| (v - y) * (v - y)));
    let denominator = (xx * yy).sqrt();
    (denominator > 0.).then(|| cov / denominator)
}
pub fn summary(sample: impl Iterator<Item = (f64, Outcome)>) -> V {
    let (mut scores, mut returns, mut losses, mut vol) = (vec![], vec![], vec![], vec![]);
    for (s, o) in sample {
        scores.push(s);
        returns.push(o.ret);
        losses.push(o.loss);
        vol.push(o.vol);
    }
    if scores.is_empty() {
        return json!({"n":0});
    }
    json!({"n":scores.len(),"ret":rounded(mean(&returns),3),"drawdown":rounded(mean(&losses),3),"vol":rounded(mean(&vol),3),
        "lossCorr":correlation(&scores,&losses).map(|x|rounded(x,4)),"volCorr":correlation(&scores,&vol).map(|x|rounded(x,4))})
}
fn study(h: &[Day], p: &[f64]) -> Result<V> {
    if h.len() < 2 {
        return Err("Invalid study series".into());
    }
    let mut horizons = vec![];
    for n in HORIZONS {
        let rows: Vec<_> = (0..h.len().saturating_sub(n))
            .map(|i| (h[i].score, outcome(&p[i..=i + n])))
            .collect();
        let bands: Vec<_> = (0..4)
            .map(|b| {
                summary(
                    rows.iter()
                        .copied()
                        .filter(|(s, _)| ((*s / 25.) as usize).min(3) == b),
                )
            })
            .collect();
        horizons.push(json!({"days":n,"total":summary(rows.iter().copied()),"bands":bands,"nonoverlap":summary(rows.iter().copied().step_by(n))}));
    }
    Ok(json!({"start":h[0].day,"end":h[h.len()-1].day,"observations":h.len(),"horizons":horizons}))
}

// Random(117) from the reference model uses the standard MT19937 init_by_array
// with one 32-bit seed word. Match getrandbits rejection sampling for moving blocks.
struct Bootstrap {
    state: [u32; 624],
    cursor: usize,
}
impl Bootstrap {
    fn new() -> Self {
        let mut s = [0u32; 624];
        s[0] = 19650218;
        let mix = |x: u32| x ^ (x >> 30);
        for i in 1..624 {
            s[i] = mix(s[i - 1])
                .wrapping_mul(1812433253)
                .wrapping_add(i as u32);
        }
        let mut i = 1;
        for phase in 0..2 {
            for _ in 0..624 - phase {
                let a = mix(s[i - 1]).wrapping_mul(if phase == 0 { 1664525 } else { 1566083941 });
                s[i] = if phase == 0 {
                    (s[i] ^ a).wrapping_add(117)
                } else {
                    (s[i] ^ a).wrapping_sub(i as u32)
                };
                i += 1;
                if i == 624 {
                    s[0] = s[623];
                    i = 1;
                }
            }
        }
        s[0] = 0x80000000;
        Self {
            state: s,
            cursor: 624,
        }
    }
    fn index(&mut self, n: usize) -> usize {
        let bits = usize::BITS - n.leading_zeros();
        loop {
            if self.cursor == 624 {
                let s = &mut self.state;
                for i in 0..624 {
                    let x = (s[i] & 0x80000000) | (s[(i + 1) % 624] & 0x7fffffff);
                    s[i] = s[(i + 397) % 624] ^ (x >> 1) ^ if x & 1 == 0 { 0 } else { 0x9908b0df };
                }
                self.cursor = 0;
            }
            let mut x = self.state[self.cursor];
            self.cursor += 1;
            x ^= x >> 11;
            x ^= (x << 7) & 0x9d2c5680;
            x ^= (x << 15) & 0xefc60000;
            x ^= x >> 18;
            let pos = (x >> (32 - bits)) as usize;
            if pos < n {
                return pos;
            }
        }
    }
}
type Pair = (f64, f64, Outcome);
fn interval(samples: &[Pair]) -> Option<[f64; 2]> {
    let n = samples.len();
    if n < 100 {
        return None;
    }
    let mut rng = Bootstrap::new();
    let mut differences = vec![];
    let (mut a, mut b, mut vol) = (
        Vec::with_capacity(n),
        Vec::with_capacity(n),
        Vec::with_capacity(n),
    );
    for _ in 0..500 {
        a.clear();
        b.clear();
        vol.clear();
        while a.len() < n {
            let start = rng.index(n - 19);
            for &(base, trial, o) in &samples[start..start + 20.min(n - a.len())] {
                a.push(base);
                b.push(trial);
                vol.push(o.vol);
            }
        }
        if let (Some(x), Some(y)) = (correlation(&b, &vol), correlation(&a, &vol)) {
            differences.push(x - y);
        }
    }
    if differences.len() < 450 {
        return None;
    }
    differences.sort_by(f64::total_cmp);
    Some([0.025, 0.975].map(|p| {
        rounded(
            differences[(p * (differences.len() - 1) as f64) as usize],
            4,
        )
    }))
}
pub fn paired(rows: &[Pair], h: usize, minimum: usize) -> V {
    if rows.len() < minimum {
        return json!({"days":h,"n":rows.len(),"status":"insufficient"});
    }
    let side = |first: bool, stride| {
        summary(
            rows.iter()
                .step_by(stride)
                .map(|&(a, b, o)| (if first { a } else { b }, o)),
        )
    };
    json!({"days":h,"base":side(true,1),"trial":side(false,1),"baseSparse":side(true,h),"trialSparse":side(false,h),"volDelta95":interval(rows)})
}
type Factors = [f64; 7];
fn dot(x: &Factors, w: &Factors) -> f64 {
    x.iter().zip(w).map(|(a, b)| a * b).sum()
}
fn simplex(v: Factors) -> Result<Factors> {
    let mut sorted = v;
    sorted.sort_by(|a, b| b.total_cmp(a));
    for n in (1..=7).rev() {
        let shift = (sorted[..n].iter().sum::<f64>() - 1.) / n as f64;
        if sorted[n - 1] > shift {
            return Ok(v.map(|x| (x - shift).max(0.)));
        }
    }
    Err("Invalid weights".into())
}
fn fit(x: &[Factors], y: &[f64]) -> Result<Factors> {
    let n = x.len() as f64;
    let columns: [Vec<f64>; 7] = std::array::from_fn(|i| {
        let avg = sum(x.iter().map(|row| row[i])) / n;
        x.iter().map(|row| (row[i] - avg) / 100.).collect()
    });
    let center = mean(y);
    let y: Vec<_> = y.iter().map(|v| (v - center) / 100.).collect();
    let cov = |a: &[f64], b: &[f64]| sum(a.iter().zip(b).map(|(u, v)| u * v)) / n;
    let gram: [Factors; 7] =
        std::array::from_fn(|i| std::array::from_fn(|j| cov(&columns[i], &columns[j])));
    let mut w = weights();
    let rhs: Factors = std::array::from_fn(|i| cov(&columns[i], &y) + PENALTY * w[i]);
    let step = 1.
        / (PENALTY
            + gram
                .iter()
                .map(|row| row.iter().map(|x| x.abs()).sum::<f64>())
                .fold(0., f64::max));
    for _ in 0..500 {
        let trial = simplex(std::array::from_fn(|i| {
            w[i] - step * (dot(&gram[i], &w) + PENALTY * w[i] - rhs[i])
        }))?;
        if trial.iter().zip(w).all(|(u, v)| (u - v).abs() < 1e-10) {
            return Ok(trial);
        }
        w = trial;
    }
    Err("Weight fit did not converge".into())
}
fn calibration(h: &[Day], p: &[f64]) -> Result<V> {
    let start = MIN_TRAIN + TARGET + 1;
    if h.len() < start + 21 {
        return Ok(V::Null);
    }
    let mut x = vec![];
    for row in h {
        let mut f = [0.; 7];
        for (i, &k) in KEYS.iter().enumerate() {
            f[i] = *row
                .factors
                .get(k)
                .filter(|&&v| (0.0..=100.0).contains(&v))
                .ok_or("Invalid calibration input")?;
        }
        x.push(f);
    }
    let freeze = date(FREEZE)?;
    let frozen = h.partition_point(|r| r.day < freeze);
    if frozen <= start {
        return Ok(V::Null);
    }
    let targets: Vec<_> = (1..h.len() - TARGET)
        .map(|i| outcome(&p[i..=i + TARGET]).vol)
        .collect();
    let mut trial = vec![0.; h.len()];
    let mut folds = vec![];
    let mut w = weights();
    for i in (start..frozen)
        .step_by(STEP)
        .chain((frozen < h.len()).then_some(frozen))
    {
        let n = i - TARGET - 1;
        // Last fitted label ends on i-1. No outcome observed in the fold may enter its weights.
        w = fit(&x[..n], &targets[..n])?;
        let stop = if i < frozen {
            (i + STEP).min(frozen)
        } else {
            h.len()
        };
        folds.push(
            json!({"start":h[i].day,"end":h[stop-1].day,"trainedThrough":h[i-1].day,
            "train":n,"weights":w.map(|v|rounded(v*100.,3))}),
        );
        for j in i..stop {
            trial[j] = dot(&w, &x[j - 1]);
        }
    }
    let compare = |begin: usize, end: usize| {
        HORIZONS.map(|n| {
            let pairs: Vec<_> = (begin..end.saturating_sub(n))
                .map(|i| (h[i - 1].score, trial[i], outcome(&p[i..=i + n])))
                .collect();
            paired(&pairs, n, 0)
        })
    };
    Ok(
        json!({"candidate":rounded(dot(&w,&x[x.len()-1]),2),"folds":folds,"rolling":compare(start,frozen),
        "holdout":compare(frozen,h.len()),"freeze":FREEZE,"keys":KEYS,"target":TARGET,"penalty":PENALTY}),
    )
}
pub(super) fn next_session(mut d: Date) -> Option<Date> {
    let years = public::CALENDAR["US_EQUITY"]["years_covered"].as_array()?;
    loop {
        d = d.succ_opt()?;
        if !years.contains(&json!(d.year())) {
            return None;
        }
        if public::is_session(d) {
            return Some(d);
        }
    }
}
fn prospective(h: &[Day], p: &[f64], records: &V) -> Result<V> {
    let mut records: Vec<(&str, &str, f64, f64)> = parse(records)?;
    records.sort_by_key(|row| DateTime::parse_from_rfc3339(row.1).ok());
    let mut seen = BTreeSet::new();
    let mut anchors = BTreeMap::new();
    for (d, t, a, b) in records {
        if !seen.insert(d) {
            continue;
        }
        let stamp = DateTime::parse_from_rfc3339(t).map_err(|_| "Invalid archived timestamp")?;
        if ![a, b].iter().all(|x| (0.0..=100.0).contains(x)) {
            return Err("Invalid archived score".into());
        }
        let cutoff = date(d)?.max(stamp.to_utc().date_naive());
        if let Some(start) = next_session(cutoff)
            && let Ok(i) = h.binary_search_by_key(&start, |row| row.day)
        {
            anchors.insert(i, (a, b));
        }
    }
    let metrics = HORIZONS.map(|n| {
        let rows: Vec<_> = anchors
            .iter()
            .filter(|&(&i, _)| {
                i + n < h.len()
                    && h[i..=i + n]
                        .windows(2)
                        .all(|pair| next_session(pair[0].day) == Some(pair[1].day))
            })
            .map(|(&i, &(a, b))| (a, b, outcome(&p[i..=i + n])))
            .collect();
        paired(&rows, n, 20)
    });
    Ok(json!({"logged":seen.len(),"metrics":metrics}))
}
pub fn run(req: &V) -> Result<V> {
    let h = history(&req["history"])?;
    let p: Vec<_> = h.iter().map(|r| r.close).collect();
    match text(&req["op"])? {
        "study" => study(&h, &p),
        "calibration" => calibration(&h, &p),
        "prospective" => prospective(&h, &p, &req["records"]),
        "comparison" => crate::gamma::comparison(&h, &parse(&req["signals"])?),
        _ => Err("Unknown study operation".into()),
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn forward_sessions() {
        let h: Vec<Day> = ["2026-12-24", "2026-12-28", "2026-12-30"]
            .into_iter()
            .map(|s| Day {
                day: date(s).unwrap(),
                close: 100.,
                score: 50.,
                factors: BTreeMap::new(),
            })
            .collect();
        let report = prospective(
            &h,
            &[100.; 3],
            &json!([
                ["2026-12-23", "2026-12-23T12:00:00Z", 20, 30],
                ["2026-12-24", "2026-12-24T12:00:00Z", 30, 40],
                ["2026-12-28", "2026-12-28T12:00:00Z", 40, 50]
            ]),
        )
        .unwrap();
        assert_eq!(report["metrics"][0]["n"], 1);
        assert_eq!(next_session(date("2027-12-31").unwrap()), None);
    }
    #[test]
    fn reference_blocks() {
        let mut r = Bootstrap::new();
        assert_eq!(
            std::array::from_fn::<_, 10, _>(|_| r.index(181)),
            [61, 46, 42, 53, 102, 40, 142, 104, 179, 30]
        );
    }
}
