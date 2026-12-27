#pragma once
//
// Metrics collection and output: trades.csv (with markouts for adverse
// selection) and bench.json (throughput, latency, PnL, inventory stats).
//
// Markouts: at fill time we record ts; mid_at(ts + delta) is resolved at
// the end of the run from the mid timeline (first sample with ts >= target,
// else the last known mid).

#include <cstdint>
#include <string>
#include <vector>

#include "exchange_sim.h"

namespace lobmm {

struct FillRecord {
  int64_t ts_ns;
  uint8_t side;
  int64_t price_tick;
  int64_t qty_lot;
  int64_t inventory_after_lots;
};

struct BenchSummary {
  uint64_t total_events = 0;
  double wall_time_s = 0.0;
  double throughput_msgs_per_s = 0.0;
  double latency_median_ns = 0.0;
  double latency_p99_ns = 0.0;
  uint64_t total_fills = 0;
  double realized_pnl_usd = 0.0;       // gross cash - fees
  double inventory_variance = 0.0;     // population variance of per-event inventory
  double mtm_pnl_net_fees_usd = 0.0;   // realized + inventory * final mid
  int64_t final_inventory_lots = 0;
  int64_t final_mid_tick = kNoPrice;
  double order_latency_ns = 0.0;
  std::string queue_mode;
  std::string strategy;
};

class MetricsLogger {
 public:
  MetricsLogger(double tick_size, double lot_size);

  void record_latency_ns(int64_t ns) { latencies_ns_.push_back(ns); }
  void record_mid(int64_t ts_ns, int64_t mid_tick);  // ignores kNoPrice
  void record_inventory(int64_t inventory_lots);
  void record_fill(const FillRecord& fr) { fills_.push_back(fr); }

  // Resolve mid at (or just after) ts_ns; kNoPrice if the timeline is empty.
  int64_t mid_at(int64_t ts_ns) const;

  // Population variance of per-event inventory samples (exact integer math).
  double inventory_variance() const;

  // Latency samples sorted ascending (for percentile computation).
  std::vector<int64_t> latencies_sorted() const;

  void write_trades_csv(const std::string& path) const;
  void write_bench_json(const std::string& path, const BenchSummary& s) const;

  const std::vector<FillRecord>& fills() const { return fills_; }

 private:
  double tick_size_;
  double lot_size_;
  std::vector<int64_t> latencies_ns_;
  std::vector<std::pair<int64_t, int64_t>> mid_timeline_;  // (ts_ns, mid_tick)
  std::vector<FillRecord> fills_;
  // inventory variance accumulators (exact via __int128)
  uint64_t inv_samples_ = 0;
  __int128 inv_sum_ = 0;
  __int128 inv_sumsq_ = 0;
};

}  // namespace lobmm
