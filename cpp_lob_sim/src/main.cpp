//
// lobmm_sim: latency-aware BTCUSDT L2 order book & market-making simulator.
//
// Single run:   lobmm_sim --events events.bin [options]
// Latency sweep: lobmm_sim --events events.bin --latency-sweep 10000,100000,1000000,10000000
//   (sweep writes bench_sweep.json + trades_<latency>.csv per run in --out-dir)

#include <cstdio>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <string>

#include "config.h"
#include "exchange_sim.h"
#include "replay.h"

int main(int argc, char** argv) {
  lobmm::CliConfig cli;
  std::string error;
  if (!lobmm::parse_cli(argc, argv, cli, error)) {
    std::cerr << "error: " << error << "\n";
    lobmm::print_usage(argv[0]);
    return 1;
  }

  const auto make_replay_cfg = [&cli](int64_t latency_ns, const std::string& out_dir,
                                      bool write_outputs) {
    lobmm::ReplayConfig rc;
    rc.events_path = cli.events_path;
    rc.order_latency_ns = latency_ns;
    rc.queue_mode = (cli.queue_mode == "optimistic") ? lobmm::QueueMode::Optimistic
                                                     : lobmm::QueueMode::Conservative;
    rc.strategy_kind = (cli.strategy == "av")
                           ? lobmm::StrategyKind::AvellanedaStoikov
                           : (cli.strategy == "tox-as")
                                 ? lobmm::StrategyKind::ToxicityAwareAS
                                 : lobmm::StrategyKind::Symmetric;
    rc.quoter.half_spread_ticks = cli.half_spread_ticks;
    rc.quoter.order_size_lots = cli.order_size_lots;
    rc.quoter.max_inventory_lots = cli.max_inventory_lots;
    rc.quoter.fee_bps = cli.fee_bps;
    rc.as_config.base_half_spread_ticks = cli.half_spread_ticks;
    rc.as_config.order_size_lots = cli.order_size_lots;
    rc.as_config.max_inventory_lots = cli.max_inventory_lots;
    rc.as_config.fee_bps = cli.fee_bps;
    rc.as_config.gamma = cli.as_gamma;
    rc.as_config.horizon_s = cli.as_horizon_s;
    rc.as_config.sigma_fallback = cli.as_sigma_fallback;
    rc.as_config.sigma_interval_ms = cli.as_sigma_interval_ms;
    rc.as_config.sigma_window = cli.as_sigma_window;
    rc.as_config.tick_size = cli.tick_size;
    rc.as_config.lot_size = cli.lot_size;
    rc.tox_config.obi_alpha = cli.tox_obi_alpha;
    rc.tox_config.obi_levels = static_cast<int>(cli.tox_obi_levels);
    rc.tox_config.tfi_window_ms = cli.tox_tfi_window_ms;
    rc.tox_config.spread_scale = cli.tox_spread_scale;
    rc.tox_config.tfi_pull_threshold = cli.tox_tfi_pull;
    rc.tick_size = cli.tick_size;
    rc.lot_size = cli.lot_size;
    rc.out_dir = out_dir;
    rc.write_outputs = write_outputs;
    return rc;
  };

  const auto print_summary = [](const std::string& label, const lobmm::ReplayResult& r) {
    const lobmm::BenchSummary& s = r.bench;
    std::cout << "=== " << label << " ===\n";
    std::cout << std::fixed << std::setprecision(2);
    std::cout << "events:        " << s.total_events << "\n";
    std::cout << "wall time:     " << s.wall_time_s << " s\n";
    std::cout << "throughput:    " << s.throughput_msgs_per_s << " msgs/s\n";
    std::cout << "latency med:   " << s.latency_median_ns << " ns\n";
    std::cout << "latency p99:   " << s.latency_p99_ns << " ns\n";
    std::cout << "fills:         " << s.total_fills << "\n";
    std::cout << "realized PnL:  $" << s.realized_pnl_usd << "\n";
    std::cout << "inv variance:  " << s.inventory_variance << " lots^2\n";
    std::cout << "MTM PnL (net): $" << s.mtm_pnl_net_fees_usd << "\n";
    std::cout << "final inv:     " << s.final_inventory_lots << " lots\n";
  };

  if (!cli.latency_sweep_ns.empty()) {
    // Latency sweep: 10us .. 10ms typical range supplied as ns values.
    std::filesystem::create_directories(cli.out_dir);
    const std::string sweep_path = cli.out_dir + "/bench_sweep.json";
    std::cout << "latency sweep over " << cli.latency_sweep_ns.size() << " values\n";
    std::ofstream sweep(sweep_path);
    sweep << "[\n";
    bool first = true;
    for (int64_t latency : cli.latency_sweep_ns) {
      const std::string run_dir =
          cli.out_dir + "/latency_" + std::to_string(latency);
      lobmm::ReplayResult r = lobmm::run_replay(make_replay_cfg(latency, run_dir, true),
                                                std::cout);
      if (!first) sweep << ",\n";
      first = false;
      // Inline the bench JSON (MetricsLogger wrote it per-run; re-emit compact).
      const lobmm::BenchSummary& s = r.bench;
      sweep << "  {\"order_latency_ns\": " << latency
            << ", \"throughput_msgs_per_s\": " << s.throughput_msgs_per_s
            << ", \"total_fills\": " << s.total_fills
            << ", \"realized_pnl_usd\": " << s.realized_pnl_usd
            << ", \"mtm_pnl_net_fees_usd\": " << s.mtm_pnl_net_fees_usd
            << ", \"inventory_variance\": " << s.inventory_variance << "}";
      print_summary("latency " + std::to_string(latency) + " ns", r);
      std::cout << "\n";
    }
    sweep << "]\n";
    std::cout << "sweep summary: " << sweep_path << "\n";
    return 0;
  }

  lobmm::ReplayResult r =
      lobmm::run_replay(make_replay_cfg(cli.order_latency_ns, cli.out_dir, true), std::cout);
  print_summary("BTCUSDT L2 replay", r);
  std::cout << "outputs: " << cli.out_dir << "/trades.csv, " << cli.out_dir
            << "/bench.json\n";
  return 0;
}
