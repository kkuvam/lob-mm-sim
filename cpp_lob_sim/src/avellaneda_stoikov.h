#pragma once
//
// Avellaneda-Stoikov baseline (practical variant).
//
//   reservation price:  r = mid_usd - q_btc * gamma * sigma2 * time_left
//   quoted spread:      spread = 2*base_half_spread_usd + gamma*sigma2*time_left
//   quotes:             bid = r - spread/2, ask = r + spread/2   (rounded to ticks)
//
// where q_btc = inventory in BTC, time_left = max(0, horizon_s - t_s), and
// sigma2 (USD^2 per second) is estimated online from mid samples taken every
// sigma_interval_ms of sim time over a trailing window (falls back to
// sigma_fallback^2 until the window warms up).
//
// The canonical paper's 2/gamma spread term is deliberately omitted: at the
// small gamma values that are sane for crypto it dominates and produces
// absurd spreads. gamma is therefore a free experimentation knob with units
// ~ 1/(BTC * USD * s) after the q*sigma2*t scaling.
//
// Quoting mechanics (one clip per side, cancel/replace on target change,
// hard inventory cap) match SymmetricQuoter so experiments isolate the
// pricing math.

#include <cstdint>
#include <deque>
#include <vector>

#include "accounting.h"
#include "event.h"
#include "exchange_sim.h"
#include "order_book.h"
#include "strategy.h"

namespace lobmm {

struct AvellanedaStoikovConfig {
  int64_t order_size_lots = 1000;
  int64_t max_inventory_lots = 50000;
  int64_t fee_bps = 0;
  int64_t base_half_spread_ticks = 2;  // minimum half-spread floor
  double gamma = 0.001;                // risk aversion (see header)
  double horizon_s = 60.0;             // terminal time from first event
  double sigma_fallback = 5.0;         // USD/sqrt(s) before warm-up
  int64_t sigma_interval_ms = 1000;    // mid sampling interval
  int sigma_window = 60;               // trailing diffs kept for variance
  double tick_size = 0.01;
  double lot_size = 1e-6;
};

class AvellanedaStoikov : public Strategy {
 public:
  explicit AvellanedaStoikov(AvellanedaStoikovConfig cfg);

  void on_book(const OrderBook& book, int64_t ts_ns) override;
  void on_trade(int64_t ts_ns, uint8_t aggressor_side, int64_t price_tick,
                int64_t qty_lot) override {
    (void)ts_ns; (void)aggressor_side; (void)price_tick; (void)qty_lot;
  }
  void on_fill(const FillReport& fill) override;
  std::vector<OrderAction> take_actions() override;
  int64_t inventory_lots() const override { return ledger_.inventory_lots; }
  int64_t realized_units() const override { return ledger_.realized_units(); }

  const Ledger& ledger() const { return ledger_; }
  int64_t bid_order_id() const { return bid_id_; }
  int64_t ask_order_id() const { return ask_id_; }

  // Exposed for tests / diagnostics.
  double sigma2_per_s() const { return sigma2_per_s_; }
  double reservation_usd() const { return reservation_usd_; }

 protected:
  // Pricing/behavior hooks for subclasses; defaults reproduce plain AS.
  // fair_mid_usd: exogenous fair-value adjustment (e.g. OBI skew).
  virtual double fair_mid_usd(const OrderBook& book, double mid_usd) const;
  // base_half_spread_usd: effective base half-spread before vol widening
  // (e.g. widened by a toxicity signal).
  virtual double base_half_spread_usd() const;
  // suppress_bid/suppress_ask: one-sided quote pull (e.g. toxic flow).
  virtual bool suppress_bid() const { return false; }
  virtual bool suppress_ask() const { return false; }

  void update_sigma(int64_t ts_ns, double mid_usd);

  AvellanedaStoikovConfig cfg_;
  Ledger ledger_;
  int64_t next_id_ = 1;
  int64_t bid_id_ = -1;
  int64_t ask_id_ = -1;
  int64_t bid_price_ = kNoPrice;
  int64_t ask_price_ = kNoPrice;
  std::vector<OrderAction> actions_;

  // Sigma estimation state.
  int64_t start_ts_ = -1;
  int64_t last_sample_ts_ = -1;
  double last_sample_mid_ = 0.0;
  std::deque<double> mid_diffs_;
  double sigma2_per_s_ = 0.0;
  double reservation_usd_ = 0.0;
};

}  // namespace lobmm
