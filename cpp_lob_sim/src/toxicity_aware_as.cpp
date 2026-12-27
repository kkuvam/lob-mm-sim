#include "toxicity_aware_as.h"

#include <cmath>

namespace lobmm {

ToxicityAwareAS::ToxicityAwareAS(const AvellanedaStoikovConfig& as_cfg,
                                 const ToxicityAwareConfig& tox_cfg)
    : AvellanedaStoikov(as_cfg), tox_cfg_(tox_cfg) {}

void ToxicityAwareAS::on_trade(int64_t ts_ns, uint8_t aggressor_side,
                               int64_t price_tick, int64_t qty_lot) {
  (void)price_tick;
  // Buyer taker (kSideBid) is aggressive buying: positive signed volume.
  const double signed_lots = static_cast<double>(qty_lot) *
                             ((aggressor_side == kSideBid) ? 1.0 : -1.0);
  tfi_events_.emplace_back(ts_ns, signed_lots);
  const int64_t window_ns = tox_cfg_.tfi_window_ms * 1'000'000LL;
  while (!tfi_events_.empty() &&
         tfi_events_.front().first < ts_ns - window_ns) {
    tfi_events_.pop_front();
  }
  update_tfi();
}

void ToxicityAwareAS::update_tfi() {
  double buy = 0.0;
  double sell = 0.0;
  for (const auto& ev : tfi_events_) {
    if (ev.second > 0) {
      buy += ev.second;
    } else {
      sell -= ev.second;
    }
  }
  tfi_ = (buy + sell) > 0.0 ? (buy - sell) / (buy + sell) : 0.0;
}

double ToxicityAwareAS::fair_mid_usd(const OrderBook& book,
                                     double mid_usd) const {
  const int64_t spread = book.spread_tick();
  if (spread == kNoPrice || spread <= 0) {
    return mid_usd;  // no spread information: no skew
  }
  const double spread_usd = static_cast<double>(spread) * cfg_.tick_size;
  const double obi = book.obi(tox_cfg_.obi_levels);
  return mid_usd + tox_cfg_.obi_alpha * obi * spread_usd;
}

double ToxicityAwareAS::base_half_spread_usd() const {
  const double base =
      static_cast<double>(cfg_.base_half_spread_ticks) * cfg_.tick_size;
  return base * (1.0 + tox_cfg_.spread_scale * std::fabs(tfi_));
}

bool ToxicityAwareAS::suppress_bid() const {
  return tfi_ < -tox_cfg_.tfi_pull_threshold;
}

bool ToxicityAwareAS::suppress_ask() const {
  return tfi_ > tox_cfg_.tfi_pull_threshold;
}

}  // namespace lobmm
