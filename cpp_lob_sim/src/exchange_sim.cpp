#include "exchange_sim.h"

#include <algorithm>

namespace lobmm {

ExchangeSim::ExchangeSim(int64_t order_latency_ns, QueueMode mode,
                         FillCallback on_fill)
    : order_latency_ns_(order_latency_ns), mode_(mode), on_fill_(std::move(on_fill)) {}

void ExchangeSim::place(int64_t ts_ns, uint8_t side, int64_t price_tick,
                        int64_t qty_lot, int64_t order_id) {
  PendingItem item;
  item.arrival_ns = ts_ns + order_latency_ns_;
  item.seq = seq_++;
  item.kind = 0;
  item.order_id = order_id;
  item.side = side;
  item.price_tick = price_tick;
  item.qty_lot = qty_lot;
  pending_places_[order_id] = item;
  pending_.push(item);
}

void ExchangeSim::cancel(int64_t ts_ns, int64_t order_id) {
  PendingItem item;
  item.arrival_ns = ts_ns + order_latency_ns_;
  item.seq = seq_++;
  item.kind = 1;
  item.order_id = order_id;
  item.side = 0;
  item.price_tick = 0;
  item.qty_lot = 0;
  pending_.push(item);
}

void ExchangeSim::activate(int64_t now_ns) {
  while (!pending_.empty() && pending_.top().arrival_ns <= now_ns) {
    const PendingItem item = pending_.top();
    pending_.pop();
    if (item.kind == 0) {
      auto pit = pending_places_.find(item.order_id);
      if (pit == pending_places_.end()) {
        continue;  // cancelled before it ever became active
      }
      pending_places_.erase(pit);
      RestingOrder o;
      o.order_id = item.order_id;
      o.side = item.side;
      o.price_tick = item.price_tick;
      o.qty_remaining = item.qty_lot;
      o.queue_ahead = book_ ? book_->qty_at(item.side, item.price_tick) : 0;
      resting_.emplace(item.order_id, o);
      (item.side == kSideBid ? bid_index_ : ask_index_)[item.price_tick]
          .push_back(item.order_id);
    } else {
      auto rit = resting_.find(item.order_id);
      if (rit != resting_.end()) {
        remove_resting(rit->second.side, rit->second.price_tick, item.order_id);
      } else {
        // Never activated (or already gone): strike the pending place if any.
        pending_places_.erase(item.order_id);
      }
    }
  }
}

void ExchangeSim::on_book_delta(uint8_t side, int64_t price_tick,
                                int64_t old_qty, int64_t new_qty) {
  if (mode_ != QueueMode::Optimistic) return;
  if (new_qty >= old_qty || old_qty <= 0) return;  // only decreases adjust
  auto& index = (side == kSideBid) ? bid_index_ : ask_index_;
  auto it = index.find(price_tick);
  if (it == index.end()) return;
  for (int64_t id : it->second) {
    auto oit = resting_.find(id);
    if (oit == resting_.end()) continue;
    oit->second.queue_ahead =
        (new_qty == 0) ? 0 : oit->second.queue_ahead * new_qty / old_qty;
  }
}

void ExchangeSim::on_book_cleared() {
  if (mode_ != QueueMode::Optimistic) return;
  for (auto& [id, o] : resting_) {
    o.queue_ahead = 0;
  }
}

void ExchangeSim::on_trade(int64_t ts_ns, uint8_t aggressor_side,
                           int64_t price_tick, int64_t qty_lot) {
  // Buyer taker hits our asks; seller taker hits our bids.
  const uint8_t hit_side = (aggressor_side == kSideBid) ? kSideAsk : kSideBid;
  auto& index = (hit_side == kSideAsk) ? ask_index_ : bid_index_;
  auto it = index.find(price_tick);
  if (it == index.end()) return;

  const std::vector<int64_t> ids = it->second;  // copy: we mutate during iteration
  for (int64_t id : ids) {
    auto oit = resting_.find(id);
    if (oit == resting_.end()) continue;
    RestingOrder& o = oit->second;
    const int64_t qa = o.queue_ahead;
    // Fill is bounded by BOTH the trade size net of queue_ahead AND what is
    // left on our order (a big trade at an empty level must not over-fill us).
    const int64_t fill =
        std::min(o.qty_remaining, std::max<int64_t>(0, qty_lot - qa));
    o.queue_ahead = std::max<int64_t>(0, qa - qty_lot);
    if (fill > 0) {
      o.qty_remaining -= fill;
      if (on_fill_) {
        on_fill_(FillReport{ts_ns, hit_side, price_tick, fill,
                            o.qty_remaining, id});
      }
      if (o.qty_remaining <= 0) {
        remove_resting(hit_side, price_tick, id);
      }
    }
  }
  // Clean up emptied index entry (iterator `it` may have been invalidated).
  auto it2 = index.find(price_tick);
  if (it2 != index.end() && it2->second.empty()) {
    index.erase(it2);
  }
}

void ExchangeSim::remove_resting(uint8_t side, int64_t price_tick,
                                 int64_t order_id) {
  resting_.erase(order_id);
  auto& index = (side == kSideBid) ? bid_index_ : ask_index_;
  auto it = index.find(price_tick);
  if (it != index.end()) {
    auto& v = it->second;
    v.erase(std::remove(v.begin(), v.end(), order_id), v.end());
    if (v.empty()) {
      index.erase(it);
    }
  }
}

int64_t ExchangeSim::queue_ahead_of(int64_t order_id) const {
  auto it = resting_.find(order_id);
  return it == resting_.end() ? -1 : it->second.queue_ahead;
}

}  // namespace lobmm
