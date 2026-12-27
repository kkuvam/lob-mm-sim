#pragma once
//
// Integer-only accounting ledger.
//
// Cash is tracked in "tick-lot" units: units = price_tick * qty_lot, where
// USD = units * tick_size * lot_size. Fees are bps of notional:
//   fee_i = units_i * fee_bps / 10000     (integer division, trunc toward 0)
// Negative fee_bps = rebate.
//
// Exact integer identities maintained:
//   gross_cash_units - fee_units == sum(fill_pnl_units)
// where fill_pnl_units[i] = sign_i * units_i - fee_i and sign is -1 for buys
// (cash out) and +1 for sells (cash in).

#include <cstdint>
#include <vector>

#include "event.h"

namespace lobmm {

struct Ledger {
  int64_t fee_bps = 0;
  int64_t inventory_lots = 0;
  int64_t gross_cash_units = 0;      // sum of signed notional (no fees)
  int64_t fee_units = 0;             // sum of per-fill fees (tick-lot units)
  std::vector<int64_t> fill_pnl_units;  // net cash flow per fill

  // side = side of OUR order that was filled: kSideBid fill => we bought.
  void record_fill(uint8_t side, int64_t price_tick, int64_t qty_lot) {
    const int64_t units = price_tick * qty_lot;
    const int64_t fee = units * fee_bps / 10000;
    const int64_t sign = (side == kSideBid) ? -1 : +1;
    gross_cash_units += sign * units;
    fee_units += fee;
    fill_pnl_units.push_back(sign * units - fee);
    inventory_lots += (side == kSideBid) ? qty_lot : -qty_lot;
  }

  // Realized PnL in tick-lot units (gross cash minus fees).
  int64_t realized_units() const { return gross_cash_units - fee_units; }
};

}  // namespace lobmm
