//! Tiny deterministic RNG (xorshift64*) with distributions needed by the
//! flow generator. No external deps; same seed => same stream, always.

pub struct Rng {
    state: u64,
    spare: Option<f64>, // Box-Muller spare
}

impl Rng {
    pub fn new(seed: u64) -> Self {
        // Avoid all-zero state.
        Self { state: seed ^ 0x9E37_79B9_7F4A_7C15, spare: None }
    }

    fn next_u64(&mut self) -> u64 {
        let mut x = self.state;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        self.state = x;
        x.wrapping_mul(0x2545_F491_4F6C_DD1D)
    }

    /// Uniform in [0, 1).
    pub fn uniform(&mut self) -> f64 {
        (self.next_u64() >> 11) as f64 / (1u64 << 53) as f64
    }

    /// Uniform integer in [0, n).
    pub fn below(&mut self, n: u64) -> u64 {
        if n <= 1 {
            0
        } else {
            self.next_u64() % n
        }
    }

    /// Exponential with the given mean.
    pub fn exp(&mut self, mean: f64) -> f64 {
        (-self.uniform().max(1e-12).ln()) * mean
    }

    /// Normal (Box-Muller), cached spare.
    pub fn normal(&mut self, mean: f64, sigma: f64) -> f64 {
        if let Some(z) = self.spare.take() {
            return mean + sigma * z;
        }
        let u1 = self.uniform().max(1e-12);
        let u2 = self.uniform();
        let r = (-2.0 * u1.ln()).sqrt();
        let theta = std::f64::consts::TAU * u2;
        self.spare = Some(r * theta.sin());
        mean + sigma * (r * theta.cos())
    }

    /// Lognormal: median `median`, log-sigma `sigma`. Returns at least `min`.
    pub fn lognormal(&mut self, median: f64, sigma: f64, min: f64) -> f64 {
        self.normal(median.ln(), sigma).exp().max(min)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn deterministic_stream() {
        let mut a = Rng::new(7);
        let mut b = Rng::new(7);
        for _ in 0..1000 {
            assert_eq!(a.next_u64(), b.next_u64());
            assert_eq!(a.uniform(), b.uniform());
            assert_eq!(a.normal(0.0, 1.0), b.normal(0.0, 1.0));
        }
    }

    #[test]
    fn uniform_in_range() {
        let mut r = Rng::new(1);
        for _ in 0..10_000 {
            let u = r.uniform();
            assert!((0.0..1.0).contains(&u));
        }
    }

    #[test]
    fn exp_mean_roughly_correct() {
        let mut r = Rng::new(2);
        let mean = 100.0;
        let mut sum = 0.0;
        let n = 100_000;
        for _ in 0..n {
            sum += r.exp(mean);
        }
        let sample_mean = sum / n as f64;
        assert!((sample_mean - mean).abs() / mean < 0.02);
    }

    #[test]
    fn normal_moments() {
        let mut r = Rng::new(3);
        let (mean, sigma) = (5.0, 2.0);
        let n = 100_000;
        let mut s = 0.0;
        let mut s2 = 0.0;
        for _ in 0..n {
            let x = r.normal(mean, sigma);
            s += x;
            s2 += x * x;
        }
        let m = s / n as f64;
        let v = s2 / n as f64 - m * m;
        assert!((m - mean).abs() < 0.05);
        assert!((v.sqrt() - sigma).abs() / sigma < 0.02);
    }
}
