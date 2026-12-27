#pragma once
//
// Minimal hand-rolled CLI parser (no external deps).

#include <cstdint>
#include <string>
#include <vector>

namespace lobmm {

struct CliConfig {
  std::string events_path;
  int64_t order_latency_ns = 100'000;  // 100 us
  std::string queue_mode = "conservative";
  std::string strategy = "symmetric";  // symmetric | av | tox-as
  int64_t half_spread_ticks = 5;
  int64_t order_size_lots = 1000;
  int64_t max_inventory_lots = 50000;
  int64_t fee_bps = 0;
  double tick_size = 0.01;
  double lot_size = 1e-6;
  std::string out_dir = "out";
  std::vector<int64_t> latency_sweep_ns;  // empty = single run
  // Avellaneda-Stoikov knobs
  double as_gamma = 0.001;
  double as_horizon_s = 60.0;
  double as_sigma_fallback = 5.0;
  int64_t as_sigma_interval_ms = 1000;
  int64_t as_sigma_window = 60;
  // ToxicityAwareAS knobs
  double tox_obi_alpha = 0.5;
  int64_t tox_obi_levels = 5;
  int64_t tox_tfi_window_ms = 5000;
  double tox_spread_scale = 1.0;
  double tox_tfi_pull = 0.5;
};

// Returns false on parse error; `error` receives a message.
bool parse_cli(int argc, char** argv, CliConfig& out, std::string& error);
void print_usage(const char* prog);

}  // namespace lobmm
