#include "metrics.h"

#include <algorithm>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <numeric>

namespace lobmm {

MetricsLogger::MetricsLogger(double tick_size, double lot_size)
    : tick_size_(tick_size), lot_size_(lot_size) {}

void MetricsLogger::record_mid(int64_t ts_ns, int64_t mid_tick) {
  if (mid_tick == kNoPrice) return;
  mid_timeline_.emplace_back(ts_ns, mid_tick);
}

void MetricsLogger::record_inventory(int64_t inventory_lots) {
  ++inv_samples_;
  inv_sum_ += inventory_lots;
  inv_sumsq_ += static_cast<__int128>(inventory_lots) * inventory_lots;
}

int64_t MetricsLogger::mid_at(int64_t ts_ns) const {
  if (mid_timeline_.empty()) return kNoPrice;
  // First sample with ts >= target.
  auto it = std::lower_bound(
      mid_timeline_.begin(), mid_timeline_.end(), ts_ns,
      [](const std::pair<int64_t, int64_t>& p, int64_t ts) { return p.first < ts; });
  if (it == mid_timeline_.end()) {
    return mid_timeline_.back().second;  // past the end: last known mid
  }
  return it->second;
}

double MetricsLogger::inventory_variance() const {
  if (inv_samples_ == 0) return 0.0;
  const double n = static_cast<double>(inv_samples_);
  const double mean = static_cast<double>(inv_sum_) / n;
  const double mean_square = static_cast<double>(inv_sumsq_) / n;  // E[x^2]
  const double var = mean_square - mean * mean;
  return var > 0.0 ? var : 0.0;
}

std::vector<int64_t> MetricsLogger::latencies_sorted() const {
  std::vector<int64_t> v = latencies_ns_;
  std::sort(v.begin(), v.end());
  return v;
}

void MetricsLogger::write_trades_csv(const std::string& path) const {
  std::ofstream out(path);
  out << "ts_ns,side,fill_price,fill_qty,inventory_after,mid_at_fill,"
         "mid_plus_100ms,mid_plus_1s,mid_plus_5s,mid_plus_30s\n";
  out << std::fixed << std::setprecision(8);
  for (const FillRecord& f : fills_) {
    const double price_usd = static_cast<double>(f.price_tick) * tick_size_;
    const double qty_btc = static_cast<double>(f.qty_lot) * lot_size_;
    const double m0 = static_cast<double>(mid_at(f.ts_ns)) * tick_size_;
    const double m100 = static_cast<double>(mid_at(f.ts_ns + 100'000'000LL)) * tick_size_;
    const double m1s = static_cast<double>(mid_at(f.ts_ns + 1'000'000'000LL)) * tick_size_;
    const double m5s = static_cast<double>(mid_at(f.ts_ns + 5'000'000'000LL)) * tick_size_;
    const double m30s = static_cast<double>(mid_at(f.ts_ns + 30'000'000'000LL)) * tick_size_;
    out << f.ts_ns << ',' << (f.side == kSideBid ? "bid" : "ask") << ','
        << price_usd << ',' << qty_btc << ',' << f.inventory_after_lots << ','
        << m0 << ',' << m100 << ',' << m1s << ',' << m5s << ',' << m30s << '\n';
  }
}

void MetricsLogger::write_bench_json(const std::string& path,
                                     const BenchSummary& s) const {
  std::ofstream out(path);
  out << std::fixed << std::setprecision(6);
  out << "{\n";
  out << "  \"total_events\": " << s.total_events << ",\n";
  out << "  \"wall_time_s\": " << s.wall_time_s << ",\n";
  out << "  \"throughput_msgs_per_s\": " << s.throughput_msgs_per_s << ",\n";
  out << "  \"latency_median_ns\": " << s.latency_median_ns << ",\n";
  out << "  \"latency_p99_ns\": " << s.latency_p99_ns << ",\n";
  out << "  \"total_fills\": " << s.total_fills << ",\n";
  out << "  \"realized_pnl_usd\": " << s.realized_pnl_usd << ",\n";
  out << "  \"inventory_variance\": " << s.inventory_variance << ",\n";
  out << "  \"mtm_pnl_net_fees_usd\": " << s.mtm_pnl_net_fees_usd << ",\n";
  out << "  \"final_inventory_lots\": " << s.final_inventory_lots << ",\n";
  out << "  \"final_mid_tick\": " << s.final_mid_tick << ",\n";
  out << "  \"order_latency_ns\": " << s.order_latency_ns << ",\n";
  out << "  \"queue_mode\": \"" << s.queue_mode << "\",\n";
  out << "  \"strategy\": \"" << s.strategy << "\"\n";
  out << "}\n";
}

}  // namespace lobmm
