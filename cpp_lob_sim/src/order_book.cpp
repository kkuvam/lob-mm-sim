#include "order_book.h"

#include <algorithm>

namespace lobmm {

namespace {

// Vector of Level sorted ascending by price_tick.
bool price_less(const Level& l, int64_t p) { return l.price_tick < p; }

}  // namespace

void OrderBook::clear() {
  bids_.clear();
  asks_.clear();
}

int64_t OrderBook::apply_delta(uint8_t side, int64_t price_tick, int64_t qty_lot) {
  auto& v = (side == kSideBid) ? bids_ : asks_;
  auto it = std::lower_bound(v.begin(), v.end(), price_tick, price_less);
  if (it != v.end() && it->price_tick == price_tick) {
    const int64_t old_qty = it->qty_lot;
    if (qty_lot == 0) {
      v.erase(it);
    } else {
      it->qty_lot = qty_lot;
    }
    return old_qty;
  }
  if (qty_lot > 0) {
    v.insert(it, Level{price_tick, qty_lot});
  }
  return 0;
}

int64_t OrderBook::apply_trade(uint8_t side, int64_t price_tick, int64_t qty_lot) {
  auto& v = (side == kSideBid) ? bids_ : asks_;
  auto it = std::lower_bound(v.begin(), v.end(), price_tick, price_less);
  if (it == v.end() || it->price_tick != price_tick) {
    return 0;  // trade at a price with no resting liquidity in our L2 view
  }
  const int64_t remaining = std::max<int64_t>(0, it->qty_lot - qty_lot);
  if (remaining == 0) {
    v.erase(it);
  } else {
    it->qty_lot = remaining;
  }
  return remaining;
}

int64_t OrderBook::qty_at(uint8_t side, int64_t price_tick) const {
  const auto& v = (side == kSideBid) ? bids_ : asks_;
  auto it = std::lower_bound(v.begin(), v.end(), price_tick, price_less);
  if (it != v.end() && it->price_tick == price_tick) {
    return it->qty_lot;
  }
  return 0;
}

int64_t OrderBook::best_bid() const {
  return bids_.empty() ? kNoPrice : bids_.back().price_tick;
}

int64_t OrderBook::best_ask() const {
  return asks_.empty() ? kNoPrice : asks_.front().price_tick;
}

int64_t OrderBook::mid_tick() const {
  const int64_t b = best_bid();
  const int64_t a = best_ask();
  if (b == kNoPrice || a == kNoPrice) return kNoPrice;
  return b + (a - b) / 2;
}

int64_t OrderBook::spread_tick() const {
  const int64_t b = best_bid();
  const int64_t a = best_ask();
  if (b == kNoPrice || a == kNoPrice) return kNoPrice;
  return a - b;
}

double OrderBook::obi(int levels) const {
  auto sum_top = [](const std::vector<Level>& v, int n, bool from_back) {
    int64_t total = 0;
    if (from_back) {
      // Bids: best = back, walk backwards.
      const size_t start = v.size() > static_cast<size_t>(n) ? v.size() - n : 0;
      for (size_t i = start; i < v.size(); ++i) total += v[i].qty_lot;
    } else {
      // Asks: best = front, walk forwards.
      const size_t n_clamped = std::min<size_t>(v.size(), static_cast<size_t>(n));
      for (size_t i = 0; i < n_clamped; ++i) total += v[i].qty_lot;
    }
    return total;
  };
  const int64_t vb = sum_top(bids_, levels, true);
  const int64_t va = sum_top(asks_, levels, false);
  if (vb + va == 0) return 0.0;
  return static_cast<double>(vb - va) / static_cast<double>(vb + va);
}

size_t OrderBook::num_levels(uint8_t side) const {
  return (side == kSideBid) ? bids_.size() : asks_.size();
}

const std::vector<Level>& OrderBook::levels(uint8_t side) const {
  return (side == kSideBid) ? bids_ : asks_;
}

}  // namespace lobmm
