//! Black–76 with the monitor's original CDF, bounds, iteration count and shock order.
//! Settlement, eligibility, quote selection and aggregation stay in TypeScript.

#[cfg(target_arch = "wasm32")]
#[link(wasm_import_module = "pricing")]
unsafe extern "C" {
    // Use the host's transcendental functions for exact parity at bisection boundaries.
    safe fn exp(x: f64) -> f64;
    safe fn log(x: f64) -> f64;
}

#[cfg(not(target_arch = "wasm32"))]
fn exp(x: f64) -> f64 {
    x.exp()
}
#[cfg(not(target_arch = "wasm32"))]
fn log(x: f64) -> f64 {
    x.ln()
}

fn density(x: f64) -> f64 {
    exp(-0.5 * x * x) / std::f64::consts::TAU.sqrt()
}

fn tail(x: f64) -> f64 {
    let t = 1.0 / (1.0 + 0.2316419 * x.abs());
    density(x)
        * t
        * (0.31938153
            + t * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429))))
}

fn cdf(x: f64, tail: f64) -> f64 {
    if x < 0.0 { tail } else { 1.0 - tail }
}

#[derive(Debug)]
pub struct Leg {
    pub iv: f64,
    pub gamma: f64,
    /// Unsigned USD per 1% forward move, from -3% to +3%.
    pub amounts: [f64; 7],
}

#[derive(Clone, Copy)]
struct Bracket {
    lo: f64,
    hi: f64,
}

impl Bracket {
    fn middle(self) -> f64 {
        (self.lo + self.hi) / 2.0
    }

    fn advance(&mut self, v: f64, below: bool) {
        if below {
            self.lo = v;
        } else {
            self.hi = v;
        }
    }
}

struct Strike {
    f: f64,
    k: f64,
    discount: f64,
    m: f64,
    root: f64,
}

const STEPS: u32 = 34;

impl Strike {
    fn new(f: f64, k: f64, t: f64, discount: f64) -> Option<Self> {
        if ![f, k, t, discount]
            .iter()
            .all(|&x| x.is_finite() && x > 0.0)
        {
            return None;
        }
        Some(Self {
            f,
            k,
            discount,
            m: log(f / k),
            root: t.sqrt(),
        })
    }

    fn bracket(&self) -> Bracket {
        Bracket {
            lo: 0.0001 * self.root,
            hi: 5.0 * self.root,
        }
    }

    fn target(&self, mid: f64, oi: f64, sign: f64) -> Option<f64> {
        let target = mid / self.discount;
        if !(sign == 1.0 || sign == -1.0)
            || !mid.is_finite()
            || !(0.0..=9_007_199_254_740_991.0).contains(&oi)
            || oi.fract() != 0.0
            || target <= (sign * (self.f - self.k)).max(0.0)
            || target >= if sign == 1.0 { self.f } else { self.k }
        {
            return None;
        }
        let bounds = self.bracket();
        if target <= self.value(bounds.lo, sign) || target >= self.value(bounds.hi, sign) {
            return None;
        }
        Some(target)
    }

    fn value(&self, v: f64, sign: f64) -> f64 {
        let d = self.m / v + v / 2.0;
        let (x, y) = (sign * d, sign * (d - v));
        sign * (self.f * cdf(x, tail(x)) - self.k * cdf(y, tail(y)))
    }

    fn solve(&self, oi: f64, sign: f64, target: f64, mut bounds: Bracket, remaining: u32) -> Leg {
        for _ in 0..remaining {
            let v = bounds.middle();
            bounds.advance(v, self.value(v, sign) < target);
        }
        let v = bounds.middle();
        let iv = v / self.root;
        let gamma = self.discount * density(self.m / v + v / 2.0) / (self.f * v);
        // Match the existing round trip through annualized IV, including rounding.
        let vol = iv * self.root;
        let amounts = std::array::from_fn(|i| {
            let shifted = self.f * (1.0 + (i as f64 - 3.0) / 100.0);
            let g =
                self.discount * density(log(shifted / self.k) / vol + vol / 2.0) / (shifted * vol);
            g * (shifted * shifted) * 100.0 * 0.01 * oi
        });
        Leg { iv, gamma, amounts }
    }

    fn pair(&self, c: f64, co: f64, p: f64, po: f64) -> [Option<Leg>; 2] {
        let call = self.target(c, co, 1.);
        let put = self.target(p, po, -1.);
        let mut call_bounds = self.bracket();
        let mut put_bounds = self.bracket();
        let mut remaining = STEPS;
        if let (Some(ct), Some(pt)) = (call, put) {
            // Both rights follow the same dyadic grid until their bisection paths
            // diverge. Share only the even normal tails and keep each side's
            // original subtraction order (including the zero branch of the CDF).
            while remaining > 0 {
                let v = call_bounds.middle();
                let d = self.m / v + v / 2.0;
                let e = d - v;
                let (a, b) = (tail(d), tail(e));
                let c_low = self.f * cdf(d, a) - self.k * cdf(e, b) < ct;
                let p_low = -(self.f * cdf(-d, a) - self.k * cdf(-e, b)) < pt;
                call_bounds.advance(v, c_low);
                put_bounds.advance(v, p_low);
                remaining -= 1;
                if c_low != p_low {
                    break;
                }
            }
        }
        [
            call.map(|target| self.solve(co, 1., target, call_bounds, remaining)),
            put.map(|target| self.solve(po, -1., target, put_bounds, remaining)),
        ]
    }
}

pub fn price(mid: f64, f: f64, k: f64, t: f64, discount: f64, sign: f64, oi: f64) -> Option<Leg> {
    let strike = Strike::new(f, k, t, discount)?;
    let target = strike.target(mid, oi, sign)?;
    Some(strike.solve(oi, sign, target, strike.bracket(), STEPS))
}

// v2 operates on one expiry at a time. Rows are [strike, call mid, call OI, put mid, put OI].
// Invalid or ineligible legs have zero IV, a value outside the inversion bracket.
pub mod batch {
    use super::*;

    pub const CAPACITY: usize = 1024;
    pub type Input = [f64; 5];
    pub type Output = [f64; 18];

    pub fn run(inputs: &[Input], outputs: &mut [Output], f: f64, t: f64, discount: f64) {
        for (&[k, c, co, p, po], row) in inputs.iter().zip(outputs) {
            let Some(strike) = Strike::new(f, k, t, discount) else {
                row.fill(0.);
                continue;
            };
            for (out, leg) in row.chunks_exact_mut(9).zip(strike.pair(c, co, p, po)) {
                if let Some(leg) = leg {
                    out[0] = leg.iv;
                    out[1] = leg.gamma;
                    out[2..].copy_from_slice(&leg.amounts);
                } else {
                    out.fill(0.);
                }
            }
        }
    }
}

#[cfg(target_arch = "wasm32")]
mod wasm {
    use super::batch::*;
    use std::cell::RefCell;

    // Each worker owns a private, fixed-size Wasm instance. The host writes inputs
    // before calling price_batch_v2 and reads outputs after the synchronous return.
    // It supplies a row count, never pointers. RefCell prevents nested mutation.
    struct Buffer {
        input: [Input; CAPACITY],
        output: [Output; CAPACITY],
    }
    thread_local! {
        static BUFFER: RefCell<Buffer> = const { RefCell::new(Buffer {
            input: [[0.; 5]; CAPACITY],
            output: [[0.; 18]; CAPACITY],
        }) };
    }

    #[unsafe(no_mangle)]
    pub extern "C" fn batch_capacity() -> usize {
        CAPACITY
    }

    #[unsafe(no_mangle)]
    pub extern "C" fn batch_input() -> *mut Input {
        BUFFER.with(|b| {
            b.try_borrow_mut()
                .map_or(std::ptr::null_mut(), |mut b| b.input.as_mut_ptr())
        })
    }

    #[unsafe(no_mangle)]
    pub extern "C" fn batch_output() -> *const Output {
        BUFFER.with(|b| {
            b.try_borrow()
                .map_or(std::ptr::null(), |b| b.output.as_ptr())
        })
    }

    #[unsafe(no_mangle)]
    pub extern "C" fn price_batch_v2(count: usize, f: f64, t: f64, discount: f64) -> usize {
        if count > CAPACITY {
            return 0;
        }
        BUFFER.with(|b| {
            let Ok(mut guard) = b.try_borrow_mut() else {
                return 0;
            };
            let b = &mut *guard;
            run(&b.input[..count], &mut b.output[..count], f, t, discount);
            count
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn batch_clears_rejected_legs_and_preserves_order() {
        let mut rows = [[123.; 18]; batch::CAPACITY];
        let mut input = [[100., 3., 5., 6., 9.]; batch::CAPACITY];
        input[0][1] = 0.;
        input[batch::CAPACITY - 1][4] = -1.;
        batch::run(&input, &mut rows, 100., 0.25, 1.);
        let call = price(3., 100., 100., 0.25, 1., 1., 5.).unwrap();
        let put = price(6., 100., 100., 0.25, 1., -1., 9.).unwrap();
        assert_eq!(rows[0][..9], [0.; 9]);
        assert_eq!(rows[0][9], put.iv);
        assert_eq!(rows[0][10], put.gamma);
        assert_eq!(rows[0][11..], put.amounts);
        assert_eq!(rows[1][0], call.iv);
        assert_eq!(rows[1][1], call.gamma);
        assert_eq!(rows[1][2..9], call.amounts);
        assert_eq!(rows[batch::CAPACITY - 1][9..], [0.; 9]);
    }

    #[test]
    fn atm_call_put_and_multiplier() {
        let call = price(7.965567455405804, 100., 100., 1., 1., 1., 5.).unwrap();
        let put = price(7.965567455405804, 100., 100., 1., 1., -1., 5.).unwrap();
        assert!((call.iv - 0.20).abs() < 2e-6);
        assert!((call.gamma - 0.01984762737).abs() < 2e-7);
        assert_eq!(call.amounts, put.amounts);
        assert_eq!(call.amounts[3], call.gamma * 10000. * 100. * 0.01 * 5.);
        assert_eq!(
            price(2., 100., 100., 0.1, 0.99, 1., 0.).unwrap().amounts,
            [0.; 7]
        );
    }

    #[test]
    fn rejects_outside_domain_and_volatility_bracket() {
        for mid in [f64::NAN, f64::INFINITY, 0., 10., 100., 101.] {
            assert!(price(mid, 100., 90., 0.2, 1., 1., 10.).is_none());
            assert!(price(mid, 90., 100., 0.2, 1., -1., 10.).is_none());
        }
        for oi in [-1., 0.5, f64::NAN, 9_007_199_254_740_992.] {
            assert!(price(5., 100., 100., 1., 1., 1., oi).is_none());
        }
        assert!(price(5., 100., 100., 0., 1., 1., 1.).is_none());
        assert!(price(5., 100., 100., 0.00001, 1., 1., 1.).is_none());
    }
}
