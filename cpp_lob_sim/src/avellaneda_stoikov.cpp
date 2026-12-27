#include "avellaneda_stoikov.h"

#include <algorithm>
#include <cmath>
#include <numeric>

namespace lobmm {

AvellanedaStoikov::AvellanedaStoikov(AvellanedaStoikovConfig cfg) : cfg_(cfg) {
  ledger_.fee_bps = cfg.fee_bps;
  sigma2_per_s_ = cfg.sigma_fallback * cfg.sigma_fallback;
}

void AvellanedaStoikov::update_sigma(int64_t ts_ns, double mid_usd) {
  if (last_sample_ts_ < 0) {
    last_sample_ts_ = ts_ns;
    last_sample_mid_ = mid_usd;
    return;
  }
  const int64_t interval_ns = cfg_.sigma_interval_ms * 1'000'000LL;
  if (ts_ns - last_sample_ts_ < interval_ns) {
    return;  // not time to sample yet
  }
  // Number of whole intervals elapsed since the last sample.
  const int steps = static_cast<int>((ts_ns - last_sample_ts_) / interval_ns);
  // We only observe one mid per call; approximate the per-step diff by the
  // total change over the elapsed steps and divide evenly. Keeps the
  // estimator simple and deterministic without a full mid history.
  const double diff = (mid_usd - last_sample_mid_) / static_cast<double>(steps);
  mid_diffs_.push_back(diff);
  while (static_cast<int>(mid_diffs_.size()) > cfg_.sigma_window) {
    mid_diffs_.pop_front();
  }
  last_sample_ts_ += static_cast<int64_t>(steps) * interval_ns;
  last_sample_mid_ = mid_usd;

  if (mid_diffs_.size() >= 5) {
    const double n = static_cast<double>(mid_diffs_.size());
    double sum = 0.0;
    for (double d : mid_diffs_) sum += d;
    const double mean = sum / n;
    double sum_sq = 0.0;
    for (double d : mid_diffs_) sum_sq += d * d;
    const double var_per_step = sum_sq / n - mean * mean;  // USD^2 per interval
    const double interval_s = cfg_.sigma_interval_ms / 1000.0;
    sigma2_per_s_ = std::max(0.0, var_per_step / interval_s);  // USD^2 per second
  }
}

void AvellanedaStoikov::on_book(const OrderBook& book, int64_t ts_ns) {
  actions_.clear();
  if (start_ts_ < 0) start_ts_ = ts_ns;

  const int64_t mid = book.mid_tick();
  if (mid == kNoPrice) {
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

  const double mid_usd = static_cast<double>(mid) * cfg_.tick_size;
  update_sigma(ts_ns, mid_usd);

  const double t_s = static_cast<double>(ts_ns - start_ts_) / 1e9;
  const double time_left = std::max(0.0, cfg_.horizon_s - t_s);
  const double q_btc = static_cast<double>(ledger_.inventory_lots) * cfg_.lot_size;

  // Fair value (hook: subclasses may skew it, e.g. by order book imbalance),
  // then the inventory-skewed reservation price.
  const double fair_usd = fair_mid_usd(book, mid_usd);
  const double skew_usd = q_btc * cfg_.gamma * sigma2_per_s_ * time_left;
  const double r_usd = fair_usd - skew_usd;
  reservation_usd_ = r_usd;

  // Spread: base half-spread (hook: may be widened by toxicity) + vol/time.
  const double base_half_usd = base_half_spread_usd();
  const double spread_usd = 2.0 * base_half_usd + cfg_.gamma * sigma2_per_s_ * time_left;

  const double bid_usd = r_usd - spread_usd / 2.0;
  const double ask_usd = r_usd + spread_usd / 2.0;

  int64_t target_bid = static_cast<int64_t>(std::llround(bid_usd / cfg_.tick_size));
  int64_t target_ask = static_cast<int64_t>(std::llround(ask_usd / cfg_.tick_size));
  if (target_bid >= target_ask) target_ask = target_bid + 1;  // never cross
  if (target_bid < 1) target_bid = 1;

  const bool can_bid = ledger_.inventory_lots + cfg_.order_size_lots <=
                           cfg_.max_inventory_lots &&
                       !suppress_bid();
  const bool can_ask = ledger_.inventory_lots - cfg_.order_size_lots >=
                           -cfg_.max_inventory_lots &&
                       !suppress_ask();

  // Bid side.
  if (bid_id_ >= 0 && (!can_bid || bid_price_ != target_bid)) {
    actions_.push_back(OrderAction{OrderAction::Cancel, 0, 0, 0, bid_id_});
    bid_id_ = -1;
    bid_price_ = kNoPrice;
  }
  if (bid_id_ < 0 && can_bid) {
    const int64_t id = next_id_++;
    actions_.push_back(OrderAction{
        OrderAction::Place, kSideBid, target_bid, cfg_.order_size_lots, id});
    bid_id_ = id;
    bid_price_ = target_bid;
  }

  // Ask side.
  if (ask_id_ >= 0 && (!can_ask || ask_price_ != target_ask)) {
    actions_.push_back(OrderAction{OrderAction::Cancel, 0, 0, 0, ask_id_});
    ask_id_ = -1;
    ask_price_ = kNoPrice;
  }
  if (ask_id_ < 0 && can_ask) {
    const int64_t id = next_id_++;
    actions_.push_back(OrderAction{
        OrderAction::Place, kSideAsk, target_ask, cfg_.order_size_lots, id});
    ask_id_ = id;
    ask_price_ = target_ask;
  }
}

void AvellanedaStoikov::on_fill(const FillReport& fill) {
  ledger_.record_fill(fill.side, fill.price_tick, fill.qty_lot);
  // Same one-clip-per-side rule as SymmetricQuoter: cancel any remainder.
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

std::vector<OrderAction> AvellanedaStoikov::take_actions() {
  std::vector<OrderAction> out = std::move(actions_);
  actions_.clear();
  return out;
}

double AvellanedaStoikov::fair_mid_usd(const OrderBook& /*book*/, double mid_usd) const {
  return mid_usd;
}

double AvellanedaStoikov::base_half_spread_usd() const {
  return static_cast<double>(cfg_.base_half_spread_ticks) * cfg_.tick_size;
}

}  // namespace lobmm
