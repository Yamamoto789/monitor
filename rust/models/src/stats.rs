//! Stable centered statistics, half-weight ties and decimal rounding at output only.
pub fn sum(it: impl IntoIterator<Item = f64>) -> f64 {
    let (mut s, mut err) = (0.0_f64, 0.0);
    for x in it {
        let next = s + x;
        err += if s.abs() >= x.abs() {
            (s - next) + x
        } else {
            (x - next) + s
        };
        s = next;
    }
    s + err
}
pub fn mean(a: &[f64]) -> f64 {
    sum(a.iter().copied()) / a.len() as f64
}
pub fn stddev(a: &[f64]) -> f64 {
    if a.len() < 2 || a.iter().all(|&x| x == a[0]) {
        return 0.0;
    }
    let c = mean(a);
    (sum(a.iter().map(|x| (x - c) * (x - c))) / a.len() as f64).sqrt()
}
pub fn z(x: f64, a: &[f64]) -> f64 {
    let s = stddev(a);
    if s == 0.0 { 0.0 } else { (x - mean(a)) / s }
}
pub fn rank(x: f64, a: &[f64]) -> f64 {
    debug_assert!(!a.is_empty());
    let mut n = 0;
    for &v in a {
        n += if v < x {
            2
        } else if v == x {
            1
        } else {
            0
        };
    }
    100.0 * (n as f64 / (2 * a.len()) as f64)
}
pub fn rounded(x: f64, digits: usize) -> f64 {
    // Formatting uses ties-to-even directly on the binary value, just as Python round.
    format!("{x:.digits$}").parse().expect("decimal float")
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stable_ranks() {
        assert_eq!(rank(2., &[1., 2., 2., 3.]), 50.);
        assert_eq!(rounded(2.675, 2), 2.67);
        assert_eq!(sum([1e16, 1., -1e16]), 1.);
        assert_eq!(z(2., &[2., 2.]), 0.);
    }
}
