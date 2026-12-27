#pragma once
//
// Replay engine: reads the flat binary event file produced by
// scripts/prep_data.py, drives the OrderBook, ExchangeSim, Strategy and
// MetricsLogger, and returns a bench summary.

#include <cstdint>
#include <ostream>
#include <string>

#include "avellaneda_stoikov.h"
#include "exchange_sim.h"
#include "metrics.h"
#include "symmetric_quoter.h"
#include "toxicity_aware_as.h"

namespace lobmm {

enum class StrategyKind { Symmetric, AvellanedaStoikov, ToxicityAwareAS };

struct ReplayConfig {
  std::string events_path;
  int64_t order_latency_ns = 100'000;  // 100 us default
  QueueMode queue_mode = QueueMode::Conservative;
  StrategyKind strategy_kind = StrategyKind::Symmetric;
  SymmetricQuoterConfig quoter;
  AvellanedaStoikovConfig as_config;
  ToxicityAwareConfig tox_config;
  double tick_size = 0.01;   // USD per price tick (for reporting)
  double lot_size = 1e-6;    // BTC per lot (for reporting)
  std::string out_dir = "out";
  bool write_outputs = true;
};

struct ReplayResult {
  BenchSummary bench;
  uint64_t fills = 0;
  int64_t final_inventory_lots = 0;
  int64_t final_mid_tick = kNoPrice;
};

ReplayResult run_replay(const ReplayConfig& cfg, std::ostream& log);

}  // namespace lobmm
