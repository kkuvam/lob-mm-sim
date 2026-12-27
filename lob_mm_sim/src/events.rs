//! Core types for the LOB / market-making simulator.
//!
//! Conventions (crypto):
//! - Prices are integer tick counts (`u64`); e.g. with tick = 0.01 USDT,
//!   price 100_000.00 is represented as 10_000_000.
//! - Quantities are integer base-asset units (`u64`); e.g. with qty scale
//!   1e-8 BTC, 0.5 BTC is 50_000_000.
//! - All times are integer timestamps in the simulator's clock unit.

/// Which side of the book an order rests on / aggresses.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Side {
    Buy,
    Sell,
}

impl Side {
    pub fn opposite(self) -> Side {
        match self {
            Side::Buy => Side::Sell,
            Side::Sell => Side::Buy,
        }
    }
}

/// Unique order identifier, assigned by the simulator.
pub type OrderId = u64;

/// A resting or aggressing order.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Order {
    pub id: OrderId,
    pub side: Side,
    /// Limit price in tick units.
    pub price: u64,
    /// Remaining quantity (base units).
    pub qty: u64,
    /// Timestamp the order entered the book.
    pub ts: u64,
}

/// A single trade between two orders.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Fill {
    pub ts: u64,
    /// The resting (maker) order.
    pub maker: OrderId,
    /// The aggressing (taker) order.
    pub taker: OrderId,
    /// Execution price in tick units (always the maker's price).
    pub price: u64,
    pub qty: u64,
}

/// Events processed by the simulator loop.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Event {
    NewOrder {
        ts: u64,
        id: OrderId,
        side: Side,
        price: u64,
        qty: u64,
    },
    Cancel {
        ts: u64,
        id: OrderId,
    },
    /// A trade occurred as a result of an event.
    Fill(Fill),
    /// End-of-simulation marker.
    Done,
}
