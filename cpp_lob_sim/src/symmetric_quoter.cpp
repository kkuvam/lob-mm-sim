#include "symmetric_quoter.h"

namespace lobmm {

SymmetricQuoter::SymmetricQuoter(SymmetricQuoterConfig cfg)
    : cfg_(cfg) {
  ledger_.fee_bps = cfg.fee_bps;
}

void SymmetricQuoter::on_book(const OrderBook& book, int64_t ts_ns) {
  (void)ts_ns;
  actions_.clear();

  const int64_t mid = book.mid_tick();
  if (mid == kNoPrice) {
    // One-sided or empty book: pull whatever we have quoting.
    if (bid_id_ >= 0) {
      actions_.push_back(OrderAction{OrderAction::Cancel, 0, 0, 0, bid_id_});
      bid_id_ = -1;
      bid_price_ = kNoPrice;
    }
    if (ask_id_ >= 0) {
      actions_.push_back(OrderAction{OrderAction::Cancel, 0, 0, 0, ask_id_});
      ask_id_ = -1;
      ask_price_ = kNoPrice;
    }
    return;
  }

  const int64_t target_bid = mid - cfg_.half_spread_ticks;
  const int64_t target_ask = mid + cfg_.half_spread_ticks;

  // Inventory cap: a side is quoted only if a full fill on it would keep
  // |inventory| <= max_inventory_lots.
  const bool can_bid =
      ledger_.inventory_lots + cfg_.order_size_lots <= cfg_.max_inventory_lots;
  const bool can_ask =
      ledger_.inventory_lots - cfg_.order_size_lots >= -cfg_.max_inventory_lots;

  // Bid side.
  if (bid_id_ >= 0 && (!can_bid || bid_price_ != target_bid)) {
    actions_.push_back(OrderAction{OrderAction::Cancel, 0, 0, 0, bid_id_});
    bid_id_ = -1;
    bid_price_ = kNoPrice;
  }
  if (bid_id_ < 0 && can_bid && target_bid > 0) {
    const int64_t id = next_id_++;
    actions_.push_back(
        OrderAction{OrderAction::Place, kSideBid, target_bid, cfg_.order_size_lots, id});
    bid_id_ = id;
    bid_price_ = target_bid;
  }

  // Ask side.
  if (ask_id_ >= 0 && (!can_ask || ask_price_ != target_ask)) {
    actions_.push_back(OrderAction{OrderAction::Cancel, 0, 0, 0, ask_id_});
    ask_id_ = -1;
    ask_price_ = kNoPrice;
  }
  if (ask_id_ < 0 && can_ask && target_ask > 0) {
    const int64_t id = next_id_++;
    actions_.push_back(
        OrderAction{OrderAction::Place, kSideAsk, target_ask, cfg_.order_size_lots, id});
    ask_id_ = id;
    ask_price_ = target_ask;
  }
}

void SymmetricQuoter::on_fill(const FillReport& fill) {
  ledger_.record_fill(fill.side, fill.price_tick, fill.qty_lot);
  // A fill consumes the quoted clip: if only part filled, cancel the
  // remainder so at most one order per side is ever live (hard cap stays
  // meaningful and we never accumulate stale resting orders).
  if (fill.order_id == bid_id_ || fill.order_id == ask_id_) {
    if (fill.qty_remaining_lot > 0) {
      actions_.push_back(
          OrderAction{OrderAction::Cancel, 0, 0, 0, fill.order_id});
    }
    if (fill.order_id == bid_id_) {
      bid_id_ = -1;
      bid_price_ = kNoPrice;
    }
    if (fill.order_id == ask_id_) {
      ask_id_ = -1;
      ask_price_ = kNoPrice;
    }
  }
}

std::vector<OrderAction> SymmetricQuoter::take_actions() {
  std::vector<OrderAction> out = std::move(actions_);
  actions_.clear();
  return out;
}

}  // namespace lobmm
