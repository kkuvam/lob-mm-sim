#pragma once
//
// ToxicityAwareAS: Avellaneda-Stoikov + toxic-flow defense.
//
// All pricing, fee, and one-clip-per-side mechanics are inherited unchanged
// from AvellanedaStoikov; this strategy only adds:
//
//  1. OBI fair-value skew:
//         fair_mid = mid + obi_alpha * obi(levels) * spread_usd
//     used in place of `mid` inside the AS reservation price.
//
//  2. Rolling trade flow imbalance (TFI): signed public-trade volume over a
//     trailing window, normalized to [-1, +1]:
//         TFI = (buy_vol - sell_vol) / (buy_vol + sell_vol)
//     where buy/sell are aggressor-side volumes (buyer taker = buy).
//
//  3. Toxicity defense:
//       - half-spread widened:  base_half * (1 + spread_scale * |TFI|)
//       - one-sided pull: TFI >  +threshold suppresses the ask (we are about
//         to be bought by informed flow); TFI < -threshold suppresses the
//         bid. Suppression behaves like the inventory cap: cancel the live
//         order and do not re-quote that side until TFI recovers.
//
// Defaults are conservative starting points for BTCUSDT experimentation.

#include <cstdint>
#include <deque>
#include <utility>

#include "avellaneda_stoikov.h"
#include "event.h"

namespace lobmm {

struct ToxicityAwareConfig {
  double obi_alpha = 0.5;           // fair-value shift per unit OBI
  int obi_levels = 5;               // depth levels used for OBI
  int64_t tfi_window_ms = 5000;     // rolling trade-flow window
  double spread_scale = 1.0;        // half-spread *= (1 + scale * |TFI|)
  double tfi_pull_threshold = 0.5;  // |TFI| above this pulls the exposed side
};

class ToxicityAwareAS : public AvellanedaStoikov {
 public:
  ToxicityAwareAS(const AvellanedaStoikovConfig& as_cfg,
                  const ToxicityAwareConfig& tox_cfg);

  // Tracks signed trade flow; everything else is inherited.
  void on_trade(int64_t ts_ns, uint8_t aggressor_side, int64_t price_tick,
                int64_t qty_lot) override;

  // Current TFI in [-1, +1]; exposed for tests / diagnostics.
  double tfi() const { return tfi_; }

 private:
  double fair_mid_usd(const OrderBook& book, double mid_usd) const override;
  double base_half_spread_usd() const override;
  bool suppress_bid() const override;
  bool suppress_ask() const override;

  void update_tfi();

  ToxicityAwareConfig tox_cfg_;
  std::deque<std::pair<int64_t, double>> tfi_events_;  // (ts_ns, signed lots)
  double tfi_ = 0.0;
};

}  // namespace lobmm
