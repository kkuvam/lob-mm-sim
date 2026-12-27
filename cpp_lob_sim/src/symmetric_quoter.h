#pragma once
//
// Baseline market-making strategy: one bid + one ask at a fixed half-spread
// around the mid, fixed size, hard inventory cap (a side stops being quoted
// once a fill on it would breach the cap). Re-quotes only when the target
// price changes or the inventory cap flips, to avoid churn under latency.
//
// Swap-in point for Avellaneda-Stoikov: implement Strategy, keep the
// ledger/fill plumbing identical.

#include <cstdint>
#include <vector>

#include "accounting.h"
#include "event.h"
#include "exchange_sim.h"
#include "order_book.h"
#include "strategy.h"

namespace lobmm {

struct SymmetricQuoterConfig {
  int64_t half_spread_ticks = 5;        // quote mid +/- this
  int64_t order_size_lots = 1000;       // fixed clip size
  int64_t max_inventory_lots = 50000;   // hard cap (absolute value)
  int64_t fee_bps = 0;                  // maker fee (+) / rebate (-), bps
};

class SymmetricQuoter : public Strategy {
 public:
  explicit SymmetricQuoter(SymmetricQuoterConfig cfg);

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

 private:
  SymmetricQuoterConfig cfg_;
  Ledger ledger_;
  int64_t next_id_ = 1;
  int64_t bid_id_ = -1;
  int64_t ask_id_ = -1;
  int64_t bid_price_ = kNoPrice;
  int64_t ask_price_ = kNoPrice;
  std::vector<OrderAction> actions_;
};

}  // namespace lobmm
