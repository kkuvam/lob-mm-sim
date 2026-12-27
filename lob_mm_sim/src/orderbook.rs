//! Limit order book with price-time-priority (FIFO) matching.
//!
//! Data structures:
//! - `levels`: price -> FIFO queue of resting orders, kept in a `BTreeMap`
//!   so best bid/ask is a frontier lookup.
//! - `orders`: order id -> (side, price, position in queue is implicit),
//!   used for O(1)-ish cancel lookups. Cancel from the middle of a level
//!   queue is O(level depth); acceptable for the simulator scale we target.
//!
//! Invariants (checked by tests):
//! - No crossed book: best bid < best ask at all times after processing.
//! - All resting quantities > 0.
//! - Fills execute at the maker's price.

use std::collections::{BTreeMap, HashMap, VecDeque};

use crate::events::{Fill, Order, OrderId, Side};

#[derive(Debug, Default)]
pub struct OrderBook {
    /// Bids: price -> FIFO queue. Highest price = best.
    bids: BTreeMap<u64, VecDeque<Order>>,
    /// Asks: price -> FIFO queue. Lowest price = best.
    asks: BTreeMap<u64, VecDeque<Order>>,
    /// Lookup for cancels: id -> (side, price).
    resting: HashMap<OrderId, (Side, u64)>,
}

impl OrderBook {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn is_empty(&self) -> bool {
        self.bids.is_empty() && self.asks.is_empty()
    }

    /// Best (highest) bid price, if any.
    pub fn best_bid(&self) -> Option<u64> {
        self.bids.keys().next_back().copied()
    }

    /// Best (lowest) ask price, if any.
    pub fn best_ask(&self) -> Option<u64> {
        self.asks.keys().next().copied()
    }

    /// Total resting quantity at a price level on one side.
    pub fn level_qty(&self, side: Side, price: u64) -> u64 {
        let levels = match side {
            Side::Buy => &self.bids,
            Side::Sell => &self.asks,
        };
        levels.get(&price).map(|q| q.iter().map(|o| o.qty).sum()).unwrap_or(0)
    }

    /// Top of book depth: (best_bid, bid_qty, best_ask, ask_qty).
    pub fn top(&self) -> Option<(u64, u64, u64, u64)> {
        let bid = self.best_bid()?;
        let ask = self.best_ask()?;
        Some((bid, self.level_qty(Side::Buy, bid), ask, self.level_qty(Side::Sell, ask)))
    }

    /// Insert a new order. If it crosses the opposite best, it matches
    /// FIFO until exhausted or no longer crossing; the remainder rests.
    /// Returns the fills generated.
    pub fn insert(&mut self, ts: u64, id: OrderId, side: Side, price: u64, qty: u64) -> Vec<Fill> {
        let mut order = Order { id, side, price, qty, ts };
        let mut fills = Vec::new();

        // Match against the opposite side while it crosses.
        while order.qty > 0 {
            let crossing = match order.side {
                Side::Buy => self.best_ask().is_some_and(|p| p <= order.price),
                Side::Sell => self.best_bid().is_some_and(|p| p >= order.price),
            };
            if !crossing {
                break;
            }

            // Pop the front of the best opposite level.
            let (maker_id, maker_price, maker_qty) = match order.side {
                Side::Buy => {
                    let p = *self.asks.keys().next().unwrap();
                    let front = self.asks.get_mut(&p).unwrap().front_mut().unwrap();
                    (front.id, front.price, front.qty)
                }
                Side::Sell => {
                    let p = *self.bids.keys().next_back().unwrap();
                    let front = self.bids.get_mut(&p).unwrap().front_mut().unwrap();
                    (front.id, front.price, front.qty)
                }
            };

            let trade_qty = order.qty.min(maker_qty);
            fills.push(Fill {
                ts,
                maker: maker_id,
                taker: order.id,
                price: maker_price, // maker's price always
                qty: trade_qty,
            });

            // Update maker.
            let maker_exhausted = match order.side {
                Side::Buy => {
                    let level = self.asks.get_mut(&maker_price).unwrap();
                    level.front_mut().unwrap().qty -= trade_qty;
                    let done = level.front().unwrap().qty == 0;
                    if done {
                        level.pop_front();
                        if level.is_empty() {
                            self.asks.remove(&maker_price);
                        }
                    }
                    done
                }
                Side::Sell => {
                    let level = self.bids.get_mut(&maker_price).unwrap();
                    level.front_mut().unwrap().qty -= trade_qty;
                    let done = level.front().unwrap().qty == 0;
                    if done {
                        level.pop_front();
                        if level.is_empty() {
                            self.bids.remove(&maker_price);
                        }
                    }
                    done
                }
            };
            if maker_exhausted {
                self.resting.remove(&maker_id);
            }

            order.qty -= trade_qty;
        }

        // Rest the remainder.
        if order.qty > 0 {
            match order.side {
                Side::Buy => self.bids.entry(order.price).or_default().push_back(order),
                Side::Sell => self.asks.entry(order.price).or_default().push_back(order),
            }
            self.resting.insert(order.id, (order.side, order.price));
        }

        fills
    }

    /// Cancel a resting order. Returns true if it was found and removed.
    pub fn cancel(&mut self, id: OrderId) -> bool {
        let Some(&(side, price)) = self.resting.get(&id) else {
            return false;
        };
        let levels = match side {
            Side::Buy => &mut self.bids,
            Side::Sell => &mut self.asks,
        };
        if let Some(queue) = levels.get_mut(&price)
            && let Some(pos) = queue.iter().position(|o| o.id == id)
        {
            queue.remove(pos);
            if queue.is_empty() {
                levels.remove(&price);
            }
            self.resting.remove(&id);
            return true;
        }
        false
    }

    pub fn is_resting(&self, id: OrderId) -> bool {
        self.resting.contains_key(&id)
    }

    /// Number of distinct price levels on one side.
    pub fn depth(&self, side: Side) -> usize {
        match side {
            Side::Buy => self.bids.len(),
            Side::Sell => self.asks.len(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn insert_resting_order_no_cross() {
        let mut book = OrderBook::new();
        let fills = book.insert(1, 100, Side::Buy, 9_900, 10);
        assert!(fills.is_empty());
        assert_eq!(book.best_bid(), Some(9_900));
        assert_eq!(book.best_ask(), None);
        assert!(book.is_resting(100));
    }

    #[test]
    fn simple_crossing_fill_at_maker_price() {
        let mut book = OrderBook::new();
        book.insert(1, 1, Side::Sell, 100, 10);
        let fills = book.insert(2, 2, Side::Buy, 100, 10);
        assert_eq!(fills, vec![Fill { ts: 2, maker: 1, taker: 2, price: 100, qty: 10 }]);
        assert!(book.is_empty());
    }

    #[test]
    fn price_priority_best_ask_fills_first() {
        let mut book = OrderBook::new();
        book.insert(1, 1, Side::Sell, 101, 5);
        book.insert(2, 2, Side::Sell, 100, 5);
        // Taker at 101 should hit the 100 ask first.
        let fills = book.insert(3, 3, Side::Buy, 101, 5);
        assert_eq!(fills.len(), 1);
        assert_eq!(fills[0].price, 100);
        assert_eq!(fills[0].maker, 2);
        assert_eq!(book.best_ask(), Some(101));
    }

    #[test]
    fn time_priority_fifo_within_level() {
        let mut book = OrderBook::new();
        book.insert(1, 1, Side::Sell, 100, 5);
        book.insert(2, 2, Side::Sell, 100, 5);
        let fills = book.insert(3, 3, Side::Buy, 100, 5);
        assert_eq!(fills[0].maker, 1); // earlier order fills first
    }

    #[test]
    fn partial_fill_leaves_remainder() {
        let mut book = OrderBook::new();
        book.insert(1, 1, Side::Sell, 100, 3);
        book.insert(2, 2, Side::Sell, 100, 4);
        let fills = book.insert(3, 3, Side::Buy, 100, 6);
        assert_eq!(fills.len(), 2);
        assert_eq!(fills[0], Fill { ts: 3, maker: 1, taker: 3, price: 100, qty: 3 });
        assert_eq!(fills[1], Fill { ts: 3, maker: 2, taker: 3, price: 100, qty: 3 });
        // Taker had 6, used 3+3, exhausted. Maker 2 has 1 left resting.
        assert_eq!(book.level_qty(Side::Sell, 100), 1);
        assert!(book.is_resting(2));
        assert!(!book.is_resting(1));
        assert!(!book.is_resting(3));
    }

    #[test]
    fn partial_fill_taker_rests_remainder() {
        let mut book = OrderBook::new();
        book.insert(1, 1, Side::Sell, 100, 10);
        let fills = book.insert(2, 2, Side::Buy, 100, 15);
        assert_eq!(fills.len(), 1);
        assert_eq!(fills[0].qty, 10);
        // 5 left over rests as a bid at 100.
        assert_eq!(book.best_bid(), Some(100));
        assert_eq!(book.level_qty(Side::Buy, 100), 5);
        assert!(book.is_resting(2));
    }

    #[test]
    fn cancel_removes_order() {
        let mut book = OrderBook::new();
        book.insert(1, 1, Side::Buy, 99, 10);
        book.insert(2, 2, Side::Buy, 99, 5);
        assert!(book.cancel(1));
        assert!(!book.is_resting(1));
        assert_eq!(book.level_qty(Side::Buy, 99), 5);
        // Cancel again: not found.
        assert!(!book.cancel(1));
        // Empty level removed.
        book.cancel(2);
        assert_eq!(book.best_bid(), None);
        assert_eq!(book.depth(Side::Buy), 0);
    }

    #[test]
    fn cancel_middle_of_queue_preserves_fifo() {
        let mut book = OrderBook::new();
        book.insert(1, 1, Side::Sell, 100, 5);
        book.insert(2, 2, Side::Sell, 100, 5);
        book.insert(3, 3, Side::Sell, 100, 5);
        assert!(book.cancel(2));
        let fills = book.insert(4, 4, Side::Buy, 100, 5);
        assert_eq!(fills[0].maker, 1);
        let fills = book.insert(5, 5, Side::Buy, 100, 5);
        assert_eq!(fills[0].maker, 3);
    }

    #[test]
    fn no_crossed_book_invariant() {
        let mut book = OrderBook::new();
        book.insert(1, 1, Side::Buy, 100, 10);
        book.insert(2, 2, Side::Sell, 101, 10);
        assert_eq!(book.top(), Some((100, 10, 101, 10)));
        // A buy at 101 fully consumes the ask; nothing should cross after.
        let fills = book.insert(3, 3, Side::Buy, 101, 10);
        assert_eq!(fills[0].price, 101);
        if let Some((bid, _, ask, _)) = book.top() {
            assert!(bid < ask);
        }
    }

    #[test]
    fn aggressive_order_sweeps_multiple_levels() {
        let mut book = OrderBook::new();
        book.insert(1, 1, Side::Sell, 100, 5);
        book.insert(2, 2, Side::Sell, 101, 5);
        book.insert(3, 3, Side::Sell, 102, 5);
        let fills = book.insert(4, 4, Side::Buy, 102, 12);
        assert_eq!(fills.len(), 3);
        assert_eq!(fills[0].qty, 5);
        assert_eq!(fills[1].qty, 5);
        assert_eq!(fills[2].qty, 2);
        assert_eq!(fills[2].price, 102);
        assert_eq!(book.level_qty(Side::Sell, 102), 3);
        assert_eq!(book.depth(Side::Sell), 1); // only 102 remains
        assert!(book.is_resting(3));
    }

    /// Tiny deterministic LCG so the randomized test needs no deps.
    struct Rng(u64);
    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 = self.0.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            self.0 >> 33
        }
        fn below(&mut self, n: u64) -> u64 {
            self.next() % n
        }
    }

    /// Randomized invariant check: after any sequence of inserts/cancels the
    /// book must never be crossed, quantities must be positive, and the
    /// resting map must agree with the level queues.
    #[test]
    fn randomized_invariants() {
        let mut book = OrderBook::new();
        let mut rng = Rng(42);
        let mut next_id = 1;

        for step in 0..20_000 {
            match rng.below(10) {
                0..=5 => {
                    let side = if rng.below(2) == 0 { Side::Buy } else { Side::Sell };
                    // Prices clustered around 10_000 to force crossings.
                    let price = 9_900 + rng.below(200);
                    let qty = 1 + rng.below(50);
                    book.insert(step, next_id, side, price, qty);
                    next_id += 1;
                }
                _ => {
                    let id = 1 + rng.below(next_id.saturating_sub(1).max(1));
                    book.cancel(id);
                }
            }

            // Invariant: never crossed.
            if let (Some(bid), Some(ask)) = (book.best_bid(), book.best_ask()) {
                assert!(bid < ask, "crossed book at step {step}: bid {bid} >= ask {ask}");
            }
        }

        // Invariant: resting map agrees with queues (checked via cancel probes).
        for id in 1..next_id {
            if book.is_resting(id) {
                assert!(book.cancel(id), "resting id {id} failed to cancel");
            }
        }
        assert!(book.is_empty());
    }
}
