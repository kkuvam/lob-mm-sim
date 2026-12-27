#pragma once
//
// Limit order book for L2 replay.
//
// Bids and asks are each stored as price-sorted contiguous vectors
// (ascending). Best bid = bids_.back(), best ask = asks_.front().
// No std::map on the hot path; insert/erase are O(levels) memmoves, which
// is fine at L2 delta rates (thousands of updates/sec).

#include <cstdint>
#include <vector>

#include "event.h"

namespace lobmm {

struct Level {
  int64_t price_tick;
  int64_t qty_lot;
};

class OrderBook {
 public:
  void clear();

  // Apply a level update: qty_lot == 0 removes the level.
  // Returns the previous quantity at that price (0 if the level did not exist).
  int64_t apply_delta(uint8_t side, int64_t price_tick, int64_t qty_lot);

  // Apply a public trade: reduces the level quantity (never below zero).
  // Returns the quantity remaining at that price after the trade.
  int64_t apply_trade(uint8_t side, int64_t price_tick, int64_t qty_lot);

  int64_t qty_at(uint8_t side, int64_t price_tick) const;

  int64_t best_bid() const;  // kNoPrice if empty
  int64_t best_ask() const;  // kNoPrice if empty
  int64_t mid_tick() const;  // (best_bid + best_ask) / 2; kNoPrice if either side empty
  int64_t spread_tick() const;  // best_ask - best_bid; kNoPrice if either side empty

  // Order book imbalance over the top `levels`: (V_bid - V_ask) / (V_bid + V_ask).
  // Returns 0.0 when either side has no quantity.
  double obi(int levels) const;

  size_t num_levels(uint8_t side) const;
  const std::vector<Level>& levels(uint8_t side) const;

 private:
  std::vector<Level> bids_;  // ascending by price
  std::vector<Level> asks_;  // ascending by price
};

}  // namespace lobmm
