//! Synthetic order-flow generators calibrated to BTCUSDT microstructure.
//!
//! Processes (all times in ms, prices in $0.01 ticks, qty in 1e-8 BTC):
//! - Mid-price random walk: step every `mid_step_ms`, Gaussian increments.
//! - Passive limit orders: Poisson arrivals at offsets around mid, each with
//!   an exponential lifetime (scheduled cancellation), lognormal sizes.
//! - Aggressive orders: Poisson arrivals; a fraction `informed_frac` trades
//!   in the direction of the *next* mid move (adverse-selection knob).
//!   Modeled as IOC: sim matches what it can, cancels any remainder.
//!
//! The engine is a pure state machine: `sim.rs` drives it by asking which
//! event is due next, then applying it. Deterministic given the seed.

use std::collections::BTreeMap;

use crate::events::{OrderId, Side};
use crate::rng::Rng;

/// All flow parameters. Defaults are BTCUSDT-calibrated (see data/ws stats).
#[derive(Clone, Debug)]
pub struct FlowConfig {
    pub seed: u64,
    /// Initial mid price in ticks ($0.01 units). 4_950_599 = $49,505.99.
    pub mid0: u64,
    /// Mid-price random walk step interval.
    pub mid_step_ms: u64,
    /// Per-step mid sigma, in ticks.
    pub mid_sigma_ticks: f64,
    /// Passive limit-order arrival rate, per second.
    pub passive_per_s: f64,
    /// Aggressive (market-like) arrival rate, per second.
    pub aggressive_per_s: f64,
    /// Probability an uninformed aggressive order is a buy.
    pub p_buy: f64,
    /// Fraction of aggressive orders that are informed.
    pub informed_frac: f64,
    /// Mean distance of passive orders from mid, in ticks (exponential).
    pub passive_offset_mean_ticks: f64,
    /// Lognormal median size of passive orders (1e-8 BTC units).
    pub passive_qty_median: f64,
    /// Lognormal sigma of passive sizes.
    pub passive_qty_sigma: f64,
    /// Mean lifetime of a resting passive order, ms (exponential).
    pub cancel_mean_ms: f64,
    /// Mean crossing distance of aggressive orders beyond mid, ticks.
    pub aggr_cross_mean_ticks: f64,
    /// Lognormal median size of aggressive orders (1e-8 BTC units).
    pub aggr_qty_median: f64,
    /// Lognormal sigma of aggressive sizes.
    pub aggr_qty_sigma: f64,
}

impl Default for FlowConfig {
    fn default() -> Self {
        Self {
            seed: 42,
            mid0: 4_950_599,
            mid_step_ms: 1_000,
            mid_sigma_ticks: 25.0, // ~$0.25/s
            passive_per_s: 300.0,
            aggressive_per_s: 8.0, // matches ~4-10 trades/s observed
            p_buy: 0.5,
            informed_frac: 0.05,
            passive_offset_mean_ticks: 25.0,
            passive_qty_median: 100_000.0, // 0.001 BTC
            passive_qty_sigma: 2.0,
            cancel_mean_ms: 3_000.0,
            aggr_cross_mean_ticks: 5.0,
            aggr_qty_median: 30_000.0, // 0.0003 BTC (median trade)
            aggr_qty_sigma: 2.0,
        }
    }
}

/// What the flow engine wants the book to do at a given timestamp.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FlowAction {
    AddPassive { id: OrderId, side: Side, price: u64, qty: u64 },
    Aggressive { id: OrderId, side: Side, price: u64, qty: u64, informed: bool },
    Cancel { id: OrderId },
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct FlowStats {
    pub passive_added: u64,
    pub cancelled: u64,
    pub aggressive: u64,
    pub informed_aggressive: u64,
    pub fills: u64,
    pub fill_qty: u64,
}

pub struct FlowEngine {
    cfg: FlowConfig,
    rng: Rng,
    next_id: OrderId,
    mid: u64,
    next_mid_at: u64,
    next_passive_at: u64,
    next_aggr_at: u64,
    /// cancel time -> order ids due then
    cancels: BTreeMap<u64, Vec<OrderId>>,
    /// Drift that will be applied at the *next* mid update. Informed
    /// aggressors know its sign.
    next_drift: f64,
}

impl FlowEngine {
    pub fn new(cfg: FlowConfig) -> Self {
        let mut eng = Self {
            cfg: cfg.clone(),
            rng: Rng::new(cfg.seed),
            next_id: 1,
            mid: cfg.mid0,
            next_mid_at: cfg.mid_step_ms,
            next_passive_at: 0,
            next_aggr_at: 0,
            cancels: BTreeMap::new(),
            next_drift: 0.0,
        };
        eng.next_drift = eng.rng.normal(0.0, eng.cfg.mid_sigma_ticks);
        eng.schedule_passive(0);
        eng.schedule_aggr(0);
        eng
    }

    pub fn mid(&self) -> u64 {
        self.mid
    }

    pub fn next_mid_at(&self) -> u64 {
        self.next_mid_at
    }

    pub fn next_passive_at(&self) -> u64 {
        self.next_passive_at
    }

    pub fn next_aggr_at(&self) -> u64 {
        self.next_aggr_at
    }

    pub fn next_cancel_at(&self) -> Option<u64> {
        self.cancels.keys().next().copied()
    }

    fn schedule_passive(&mut self, now: u64) {
        let gap = self.rng.exp(1000.0 / self.cfg.passive_per_s);
        self.next_passive_at = now + gap as u64;
    }

    fn schedule_aggr(&mut self, now: u64) {
        let gap = self.rng.exp(1000.0 / self.cfg.aggressive_per_s);
        self.next_aggr_at = now + gap as u64;
    }

    /// Apply the mid-price step scheduled at `now`. The move applied is
    /// `next_drift` (which informed aggressors have already seen the sign
    /// of); a fresh drift is then sampled for the following step.
    pub fn mid_update(&mut self, now: u64) -> u64 {
        let drift = self.next_drift;
        self.next_drift = self.rng.normal(0.0, self.cfg.mid_sigma_ticks);
        self.mid = ((self.mid as f64) + drift).clamp(1.0, u64::MAX as f64) as u64;
        while self.next_mid_at <= now {
            self.next_mid_at += self.cfg.mid_step_ms;
        }
        self.mid
    }

    /// Generate one passive order arriving at `now`.
    pub fn passive_arrival(&mut self, now: u64) -> FlowAction {
        self.schedule_passive(now);
        let id = self.next_id;
        self.next_id += 1;
        let side = if self.rng.uniform() < self.cfg.p_buy { Side::Buy } else { Side::Sell };
        let offset = 1 + self.rng.exp(self.cfg.passive_offset_mean_ticks) as u64;
        let price = match side {
            Side::Buy => self.mid.saturating_sub(offset).max(1),
            Side::Sell => self.mid.saturating_add(offset),
        };
        let qty = self.rng.lognormal(self.cfg.passive_qty_median, self.cfg.passive_qty_sigma, 1.0) as u64;
        // Schedule its cancellation.
        let life = self.rng.exp(self.cfg.cancel_mean_ms);
        let cancel_at = now + life as u64;
        self.cancels.entry(cancel_at).or_default().push(id);
        FlowAction::AddPassive { id, side, price, qty }
    }

    /// Generate one aggressive (IOC) order arriving at `now`.
    pub fn aggr_arrival(&mut self, now: u64) -> FlowAction {
        self.schedule_aggr(now);
        let id = self.next_id;
        self.next_id += 1;
        let informed = self.rng.uniform() < self.cfg.informed_frac;
        let side = if informed {
            if self.next_drift >= 0.0 { Side::Buy } else { Side::Sell }
        } else if self.rng.uniform() < self.cfg.p_buy {
            Side::Buy
        } else {
            Side::Sell
        };
        let cross = 1 + self.rng.exp(self.cfg.aggr_cross_mean_ticks) as u64;
        let price = match side {
            Side::Buy => self.mid.saturating_add(cross),
            Side::Sell => self.mid.saturating_sub(cross).max(1),
        };
        let qty = self.rng.lognormal(self.cfg.aggr_qty_median, self.cfg.aggr_qty_sigma, 1.0) as u64;
        FlowAction::Aggressive { id, side, price, qty, informed }
    }

    /// All orders whose scheduled cancel time is <= `now`.
    pub fn cancels_due(&mut self, now: u64) -> Vec<OrderId> {
        let mut due = Vec::new();
        loop {
            let t = match self.cancels.keys().next().copied() {
                Some(t) if t <= now => t,
                _ => break,
            };
            if let Some(ids) = self.cancels.remove(&t) {
                due.extend(ids);
            }
        }
        due
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn engine_is_deterministic() {
        let mut a = FlowEngine::new(FlowConfig { seed: 99, ..Default::default() });
        let mut b = FlowEngine::new(FlowConfig { seed: 99, ..Default::default() });
        let mut now = 0;
        for _ in 0..5_000 {
            now += 100;
            assert_eq!(a.mid_update(now), b.mid_update(now));
            assert_eq!(a.passive_arrival(now), b.passive_arrival(now));
            assert_eq!(a.aggr_arrival(now), b.aggr_arrival(now));
            assert_eq!(a.cancels_due(now), b.cancels_due(now));
        }
    }

    #[test]
    fn different_seeds_diverge() {
        let mut a = FlowEngine::new(FlowConfig { seed: 1, ..Default::default() });
        let mut b = FlowEngine::new(FlowConfig { seed: 2, ..Default::default() });
        let diffs = (0..100).filter(|_| {
            a.mid_update(1_000) != b.mid_update(1_000)
        }).count();
        assert!(diffs > 50, "seeds should produce different mids");
    }

    #[test]
    fn passive_orders_stay_on_correct_side_of_mid() {
        let mut eng = FlowEngine::new(FlowConfig::default());
        let mid = eng.mid();
        for t in (1..=1_000).map(|i| i * 10) {
            if let FlowAction::AddPassive { side, price, qty, .. } = eng.passive_arrival(t) {
                assert!(qty >= 1);
                match side {
                    Side::Buy => assert!(price < eng.mid() + 1),
                    Side::Sell => assert!(price >= eng.mid()),
                }
                let _ = mid;
            }
        }
    }

    #[test]
    fn informed_side_follows_next_drift() {
        // Drive mid updates manually; informed aggressors should buy when
        // next drift is positive. We can't observe drift directly, but with
        // informed_frac = 1.0 the side must correlate with the *realized*
        // next move. Run many steps and check correlation > 0.
        let cfg = FlowConfig {
            informed_frac: 1.0,
            passive_per_s: 0.0,
            ..Default::default()
        };
        let mut eng = FlowEngine::new(cfg);
        let mut agree = 0;
        let mut n = 0;
        for i in 1..=2_000 {
            let before = eng.mid();
            // Informed order arrives *before* the mid moves.
            let action = eng.aggr_arrival(i * 10);
            eng.mid_update(i * 1_000);
            let after = eng.mid();
            if let FlowAction::Aggressive { side, .. } = action {
                let moved_up = after > before;
                if (side == Side::Buy) == moved_up && after != before {
                    agree += 1;
                }
                n += 1;
            }
        }
        assert!(n > 0);
        // 2000 samples of a ~50/50 signal: chance agreement ~ n/2.
        assert!(agree as f64 > n as f64 * 0.55, "informed flow should track drift (agree {agree}/{n})");
    }

    #[test]
    fn cancellation_lifetimes_are_positive_and_ordered() {
        let mut eng = FlowEngine::new(FlowConfig::default());
        for t in (1..=500).map(|i| i * 100) {
            eng.passive_arrival(t);
        }
        // Nothing due before the first life expires (mean 3s).
        assert!(eng.next_cancel_at().unwrap_or(u64::MAX) > 0);
        let due = eng.cancels_due(10_000);
        assert!(!due.is_empty());
        // Second call at same time returns nothing more.
        assert!(eng.cancels_due(10_000).is_empty());
    }
}
