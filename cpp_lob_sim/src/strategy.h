#pragma once
//
// Strategy interface. Strategies observe book/trade events and fill reports,
// and emit Place/Cancel actions. Action order ids are assigned by the
// strategy (must be unique within the exchange it talks to).

#include <cstdint>
#include <vector>

#include "event.h"
#include "exchange_sim.h"
#include "order_book.h"

namespace lobmm {

struct OrderAction {
  enum Kind : uint8_t { Place = 0, Cancel = 1 };
  Kind kind;
  uint8_t side;
  int64_t price_tick;
  int64_t qty_lot;
  int64_t order_id;  // valid for Cancel (and filled in by replay for Place)
};

class Strategy {
 public:
  virtual ~Strategy() = default;

  // Called after every book-affecting event (delta, trade, snapshot).
  virtual void on_book(const OrderBook& book, int64_t ts_ns) = 0;

  // Called for every public trade (aggressor side convention, see event.h).
  virtual void on_trade(int64_t ts_ns, uint8_t aggressor_side,
                        int64_t price_tick, int64_t qty_lot) = 0;

  // Called when one of our resting orders fills (partially or fully).
  virtual void on_fill(const FillReport& fill) = 0;

  // Actions to enqueue for the current event. Called once per event after
  // the on_* hooks; the strategy clears its internal list.
  virtual std::vector<OrderAction> take_actions() = 0;

  virtual int64_t inventory_lots() const = 0;

  // Realized PnL in tick-lot units (gross cash minus fees), for reporting.
  virtual int64_t realized_units() const = 0;
};

}  // namespace lobmm
