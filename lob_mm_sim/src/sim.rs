//! Deterministic event-loop simulator: drives the flow engine against the
//! order book, samples book state, and collects statistics.
//!
//! Loop structure: at each step, compute the earliest scheduled event
//! (mid update / passive arrival / aggressive arrival / cancellation /
//! stats sample), advance the clock to it, and apply all events due at
//! that timestamp in a fixed order: mid -> passive -> aggressive -> cancel
//! -> stats. Deterministic given the seed; no wall-clock reads.

use crate::events::{Fill, Side};
use crate::flow::{FlowAction, FlowConfig, FlowEngine, FlowStats};
use crate::orderbook::OrderBook;

/// One sampled book state.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct BookSample {
    pub ts: u64,
    pub mid: u64,
    pub best_bid: Option<u64>,
    pub best_ask: Option<u64>,
    pub bid_qty: u64,
    pub ask_qty: u64,
    /// Microprice: qty-weighted mid of top two levels, in tick*qty units
    /// (divide by total qty for price). Avoids float division on hot path.
    pub microprice_num: u128,
    pub microprice_den: u128,
}

impl BookSample {
    pub fn spread(&self) -> Option<u64> {
        match (self.best_bid, self.best_ask) {
            (Some(b), Some(a)) if a >= b => Some(a - b),
            _ => None,
        }
    }

    pub fn microprice(&self) -> Option<u64> {
        Some((self.microprice_num.checked_div(self.microprice_den)?) as u64)
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct SimStats {
    pub samples: u64,
    pub filled_samples: u64,
    pub spread_sum_ticks: u128,
    pub spread_max_ticks: u64,
    pub bid_qty_sum: u128,
    pub ask_qty_sum: u128,
    /// Sum of |microprice - mid| in ticks over filled samples.
    pub microprice_dev_sum_ticks: u128,
    pub fills: u64,
    pub fill_qty: u64,
    /// Fill notional in tick*qty units (for VWAP-ish analysis).
    pub fill_price_qty_sum: u128,
}

impl SimStats {
    pub fn avg_spread_ticks(&self) -> Option<f64> {
        if self.filled_samples == 0 {
            None
        } else {
            Some(self.spread_sum_ticks as f64 / self.filled_samples as f64)
        }
    }

    pub fn vwap(&self) -> Option<f64> {
        if self.fill_qty == 0 {
            None
        } else {
            Some(self.fill_price_qty_sum as f64 / self.fill_qty as f64)
        }
    }
}

pub struct SimReport {
    pub samples: Vec<BookSample>,
    pub stats: SimStats,
    pub flow: FlowStats,
    pub final_mid: u64,
}

/// Run the simulation for `duration_ms` of sim time, sampling every
/// `sample_every_ms`.
pub fn run(cfg: &FlowConfig, duration_ms: u64, sample_every_ms: u64) -> SimReport {
    let mut eng = FlowEngine::new(cfg.clone());
    let mut book = OrderBook::new();
    let mut flow_stats = FlowStats::default();
    let mut stats = SimStats::default();
    let mut samples = Vec::new();
    let mut now = 0u64;

    // Seed the book so aggressive orders have something to hit: a thin
    // ladder of passive orders on both sides.
    seed_book(&mut eng, &mut book, 0);

    let mut next_sample = sample_every_ms;

    while now < duration_ms {
        // Earliest scheduled event.
        let mut t = duration_ms;
        t = t.min(eng.next_mid_at());
        t = t.min(eng.next_passive_at());
        t = t.min(eng.next_aggr_at());
        if let Some(c) = eng.next_cancel_at() {
            t = t.min(c);
        }
        t = t.min(next_sample);
        if t <= now {
            // Should not happen (all schedules advance strictly), but
            // guarantee progress regardless.
            break;
        }
        now = t;

        // Fixed processing order at this timestamp.
        if now == eng.next_mid_at() {
            eng.mid_update(now);
        }
        while eng.next_passive_at() <= now {
            match eng.passive_arrival(now) {
                FlowAction::AddPassive { id, side, price, qty } => {
                    flow_stats.passive_added += 1;
                    let fills = book.insert(now, id, side, price, qty);
                    record_fills(&mut flow_stats, &mut stats, &fills);
                }
                _ => unreachable!(),
            }
        }
        while eng.next_aggr_at() <= now {
            match eng.aggr_arrival(now) {
                FlowAction::Aggressive { id, side, price, qty, informed } => {
                    // IOC semantics: match what crosses, cancel the rest.
                    flow_stats.aggressive += 1;
                    if informed {
                        flow_stats.informed_aggressive += 1;
                    }
                    let fills = book.insert(now, id, side, price, qty);
                    if book.is_resting(id) {
                        book.cancel(id);
                    }
                    record_fills(&mut flow_stats, &mut stats, &fills);
                }
                _ => unreachable!(),
            }
        }
        for id in eng.cancels_due(now) {
            if book.cancel(id) {
                flow_stats.cancelled += 1;
            }
        }
        if now >= next_sample {
            while next_sample <= now {
                next_sample += sample_every_ms;
            }
            let s = sample(&eng, &book, now);
            accumulate(&mut stats, &s);
            samples.push(s);
        }
    }

    SimReport {
        samples,
        stats,
        flow: flow_stats,
        final_mid: eng.mid(),
    }
}

fn seed_book(eng: &mut FlowEngine, book: &mut OrderBook, now: u64) {
    // A few passive orders each side around the initial mid.
    for _ in 0..10 {
        match eng.passive_arrival(now) {
            FlowAction::AddPassive { id, side, price, qty } => {
                book.insert(now, id, side, price, qty);
            }
            _ => unreachable!(),
        }
    }
}

fn record_fills(flow: &mut FlowStats, stats: &mut SimStats, fills: &[Fill]) {
    for f in fills {
        flow.fills += 1;
        flow.fill_qty += f.qty;
        stats.fills += 1;
        stats.fill_qty += f.qty;
        stats.fill_price_qty_sum += f.price as u128 * f.qty as u128;
    }
}

fn sample(eng: &FlowEngine, book: &OrderBook, ts: u64) -> BookSample {
    let bid = book.best_bid();
    let ask = book.best_ask();
    let bid_qty = bid.map(|p| book.level_qty(Side::Buy, p)).unwrap_or(0);
    let ask_qty = ask.map(|p| book.level_qty(Side::Sell, p)).unwrap_or(0);
    let (num, den) = match (bid, ask) {
        (Some(b), Some(a)) => {
            let num = (b as u128) * (ask_qty as u128) + (a as u128) * (bid_qty as u128);
            let den = (bid_qty as u128) + (ask_qty as u128);
            (num, den)
        }
        _ => (0, 0),
    };
    BookSample {
        ts,
        mid: eng.mid(),
        best_bid: bid,
        best_ask: ask,
        bid_qty,
        ask_qty,
        microprice_num: num,
        microprice_den: den,
    }
}

fn accumulate(stats: &mut SimStats, s: &BookSample) {
    stats.samples += 1;
    if let Some(spread) = s.spread() {
        stats.filled_samples += 1;
        stats.spread_sum_ticks += spread as u128;
        stats.spread_max_ticks = stats.spread_max_ticks.max(spread);
    }
    stats.bid_qty_sum += s.bid_qty as u128;
    stats.ask_qty_sum += s.ask_qty as u128;
    if let (Some(mp), Some(mid)) = (s.microprice(), Some(s.mid)) {
        stats.microprice_dev_sum_ticks += mp.abs_diff(mid) as u128;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn deterministic_runs() {
        let cfg = FlowConfig { seed: 7, ..Default::default() };
        let a = run(&cfg, 60_000, 1_000);
        let b = run(&cfg, 60_000, 1_000);
        assert_eq!(a.samples, b.samples);
        assert_eq!(a.stats, b.stats);
        assert_eq!(a.flow, b.flow);
        assert_eq!(a.final_mid, b.final_mid);
    }

    #[test]
    fn different_seeds_differ() {
        let a = run(&FlowConfig { seed: 1, ..Default::default() }, 60_000, 1_000);
        let b = run(&FlowConfig { seed: 2, ..Default::default() }, 60_000, 1_000);
        assert_ne!(a.final_mid, b.final_mid);
    }

    #[test]
    fn book_never_crosses_and_spread_positive() {
        let cfg = FlowConfig::default();
        let report = run(&cfg, 120_000, 500);
        for s in &report.samples {
            if let (Some(bid), Some(ask)) = (s.best_bid, s.best_ask) {
                assert!(bid < ask, "crossed book at ts {}: bid {} ask {}", s.ts, bid, ask);
            }
            if let Some(spread) = s.spread() {
                assert!(spread >= 1);
            }
        }
    }

    #[test]
    fn trades_happen_at_realistic_rate() {
        // 8 aggr/s over 60s ~ 480 aggressive orders; a fraction should fill.
        let cfg = FlowConfig::default();
        let report = run(&cfg, 60_000, 1_000);
        assert!(report.flow.aggressive > 300, "expected ~480 aggressive orders, got {}", report.flow.aggressive);
        assert!(report.stats.fills > 0, "expected some fills in 60s");
        // Fill qty sanity: median aggr size 0.0003 BTC = 30_000 units;
        // total should be positive but not absurd.
        assert!(report.stats.fill_qty > 0);
    }

    #[test]
    fn microprice_between_bid_and_ask() {
        let report = run(&FlowConfig::default(), 60_000, 1_000);
        for s in &report.samples {
            if let (Some(mp), Some(bid), Some(ask)) = (s.microprice(), s.best_bid, s.best_ask) {
                assert!(
                    (bid..=ask).contains(&mp),
                    "microprice {mp} outside [{bid}, {ask}] at ts {}",
                    s.ts
                );
            }
        }
    }
}
